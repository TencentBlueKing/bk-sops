# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community
Edition) available.
Copyright (C) 2017 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at
http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import os
from datetime import timedelta
from hashlib import sha256
from itertools import islice

from blueapps.settings import blueapps_settings
from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import SpanContext, SpanKind, Status, StatusCode, TraceFlags

from gcloud.analysis_statistics.execution_nodes import collect_attempts, effective_ms
from gcloud.analysis_statistics.models import TaskExecutionTrace
from gcloud.analysis_statistics.trace_context import eligible

BATCH_SIZE = 256


def stable_id(key, length=8):
    # 相同的实例和执行记录在补偿重试时必须重用 ID。
    return int.from_bytes(sha256(key.encode()).digest()[:length], "big") or 1


def build_spans(task, context, resource):
    instance = task.pipeline_instance
    start, end = instance.start_time, instance.finish_time
    execution_id = instance.instance_id
    trace_id = int(context["trace_id"], 16) if context.get("trace_id") else stable_id(execution_id, 16)
    parent_id = int(context["parent_id"], 16) if context.get("parent_id") else None
    root_id = stable_id(execution_id)
    scope = InstrumentationScope("gcloud.task_execution")
    attrs = {
        "app_code": settings.APP_CODE,
        "async_task.id": task.id,
        "async_task.execution_id": execution_id,
        "async_task.root_task_id": task.id,
        "async_task.project_id": task.project_id,
        "async_task.bk_biz_id": task.project.bk_biz_id,
        "async_task.tenant_id": task.project.tenant_id,
        "async_task.template_source": task.template_source,
        "async_task.template_id": task.template_id or None,
        "async_task.create_method": task.create_method,
        "async_task.create_source": context.get("source", task.create_method),
        "async_task.creator_app": context.get("creator_app"),
        "caller.app_code": context.get("caller")
        or (task.create_info if task.create_method in ("api", "mcp") else None),
        "agent.info.code": context.get("agent"),
        "agent.session.executor": context.get("executor"),
    }

    def span_context(span_id, remote=False):
        return SpanContext(trace_id, span_id, is_remote=remote, trace_flags=TraceFlags(TraceFlags.SAMPLED))

    def span(name, key, parent, begin, finish, success, fields, kind):
        return ReadableSpan(
            name=name,
            context=span_context(key),
            parent=span_context(parent, kind == SpanKind.SERVER) if parent else None,
            kind=kind,
            resource=resource,
            instrumentation_scope=scope,
            start_time=int(begin.timestamp() * 1000000) * 1000,
            end_time=int(finish.timestamp() * 1000000) * 1000,
            status=Status(StatusCode.UNSET if success is None else StatusCode.OK if success else StatusCode.ERROR),
            attributes={k: v for k, v in {**attrs, **fields}.items() if v is not None and v != ""},
        )

    attempts = list(collect_attempts(task))
    for attempt in attempts:
        state = attempt.attrs["node.status"]
        yield span(
            "async_task.node.execution",
            stable_id(attempt.key),
            stable_id(attempt.parent) if attempt.parent else root_id,
            attempt.start,
            attempt.end,
            None if state == "UNKNOWN" else state == "FINISHED",
            attempt.attrs,
            SpanKind.INTERNAL,
        )

    success = instance.is_finished and not instance.is_revoked
    fields = {
        "async_task.name": instance.name,
        "async_task.template_name": instance.template.name if instance.template_id else None,
        "async_task.executor": instance.executor,
        "async_task.engine_version": task.engine_ver,
        "async_task.node_count": len(attempts),
        "async_task.url": task.task_url(task.project_id, task.id),
        "async_task.status": "FINISHED" if success else "REVOKED",
        "async_task.duration_ms": round((end - start).total_seconds() * 1000),
        "execute_time": effective_ms(attempts, start, end) // 1000 if success else 0,
    }
    if context.get("planned_ms") is not None:
        actual = int(start.timestamp() * 1000)
        fields.update(
            {
                "async_task.clocked_task_id": context["clocked_id"],
                "async_task.plan_start_time": context["planned_ms"],
                "async_task.actual_start_time": actual,
                "async_task.schedule_delay_ms": max(0, actual - context["planned_ms"]),
            }
        )
    # 最后一批才发送任务汇总，避免明细发送失败时提前记账。
    yield span("async_task.execution", root_id, parent_id, start, end, success, fields, SpanKind.SERVER)


def export_task(task, context):
    # 使用同步批量导出获取每批 OTLP 响应，避免全局异步处理器队列满时静默丢弃。
    if settings.TASK_TRACE_ENDPOINT:
        # 指定独立接收端时禁止把默认 APM 的凭证转发到其他地址。
        endpoint = settings.TASK_TRACE_ENDPOINT
        token = os.getenv("BKAPP_TASK_TRACE_TOKEN")
        data_id = os.getenv("BKAPP_TASK_TRACE_DATA_ID")
        if not data_id or not data_id.isdecimal() or int(data_id) <= 0:
            raise ValueError("A dedicated task trace endpoint requires a positive BKAPP_TASK_TRACE_DATA_ID")
    else:
        endpoint = os.getenv("BKAPP_OTEL_GRPC_HOST") or blueapps_settings.BKAPP_OTEL_GRPC_HOST
        token = os.getenv("BKAPP_OTEL_BK_DATA_TOKEN") or blueapps_settings.BKAPP_OTEL_BK_DATA_TOKEN
        data_id = os.getenv("BKAPP_OTEL_BK_DATA_ID") or blueapps_settings.BKAPP_OTEL_BK_DATA_ID
    if not endpoint or not token:
        raise ValueError("Missing task trace OTLP endpoint or data token")
    resource = Resource(
        attributes={"service.name": settings.APP_CODE, "bk.data.token": token, "bk_data_id": int(data_id or 0)}
    )
    exporter = OTLPSpanExporter(endpoint=endpoint, timeout=10)
    try:
        spans = build_spans(task, context, resource)
        while batch := list(islice(spans, BATCH_SIZE)):
            if exporter.export(batch) != SpanExportResult.SUCCESS:
                raise RuntimeError("Task trace OTLP export failed")
    finally:
        exporter.shutdown()


def report(task):
    if not eligible(task):
        return
    instance = task.pipeline_instance
    if not instance or instance.is_expired or not task.project_id:
        return
    if not instance.finish_time or not (instance.is_finished or instance.is_revoked):
        # 归档消息可能在事务提交前被消费。
        raise RuntimeError("Task terminal state is not visible")
    if not instance.start_time:
        return
    record, _ = TaskExecutionTrace.objects.get_or_create(task=task)
    if record.reported_at:
        return
    now = timezone.now()
    lease = now + timedelta(minutes=10)
    pending = TaskExecutionTrace.objects.filter(pk=record.pk, reported_at__isnull=True)
    if not pending.filter(Q(lease_until=None) | Q(lease_until__lt=now)).update(lease_until=lease):
        return
    owned = pending.filter(lease_until=lease)
    try:
        export_task(task, record.context)
    except Exception:
        owned.update(lease_until=None)
        raise
    owned.update(lease_until=None, reported_at=timezone.now())
