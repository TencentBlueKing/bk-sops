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

import logging
import os
import threading
import time
from hashlib import sha256
from itertools import islice

import grpc
from blueapps.settings import blueapps_settings
from django.conf import settings
from opentelemetry.attributes import BoundedAttributes
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import SpanContext, SpanKind, Status, StatusCode, TraceFlags

from gcloud.analysis_statistics.execution_nodes import classification_policy, collect_attempts, effective_ms
from gcloud.analysis_statistics.trace_context import (
    GATEWAY_CREATE_METHODS,
    eligible,
    read_context,
    resolve_clocked_context,
)

logger = logging.getLogger("celery")
# 旧版纯 Python Protobuf 编解码开销较大，限制单批大小以降低请求超时风险。
BATCH_SIZE = 64
COLLECT_SECONDS = 300
EXPORT_SECONDS = 45


class CollectorUnavailable(RuntimeError):
    pass


class CircuitBreaker:
    """每个专用 Worker 独立熔断，避免接收端不可用时持续请求。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.failures = 0
        self.until = 0

    def is_open(self):
        with self.lock:
            return time.monotonic() < self.until

    def failed(self):
        with self.lock:
            self.failures += 1
            if self.failures >= 3:
                self.until = time.monotonic() + 60

    def succeeded(self):
        with self.lock:
            self.failures = 0
            self.until = 0


breaker = CircuitBreaker()


class TaskSpanExporter(OTLPSpanExporter):
    def send_batch(self, batch, timeout):
        # 复用固定版本 SDK 的 TLS、认证和编码。1.11 的 export 丢弃部分拒收响应且同步睡眠重试。
        try:
            response = self._client.Export(request=self._translate_data(batch), metadata=self._headers, timeout=timeout)
        except grpc.RpcError as exc:
            raise CollectorUnavailable(f"OTLP request failed: {exc.code()}") from None
        # 1.11 的响应类型尚未声明 partial_success，Protobuf 会保留未知字段。
        # 按 OTLP 响应中的字段编号读取 partial_success(1).rejected_spans(1)。
        rejected = 0
        for field in response.UnknownFields():
            if field.field_number == 1 and field.wire_type == 2:
                partial = type(response).FromString(field.data)
                for item in partial.UnknownFields():
                    if item.field_number == 1 and item.wire_type == 0:
                        rejected = item.data
        if rejected:
            raise CollectorUnavailable(f"OTLP rejected {rejected} spans")


def stable_id(key, length=8):
    # 重复收到同一执行记录时使用稳定 ID，便于下游去重。
    return int.from_bytes(sha256(key.encode()).digest()[:length], "big") or 1


def build_spans(task, context, resource, collected=None):
    context = resolve_clocked_context(task, context)
    policy = context.get("classification") or classification_policy()
    instance = task.pipeline_instance
    start, end = instance.start_time, instance.finish_time
    execution_id = instance.instance_id
    trace_id = int(context["trace_id"], 16) if context.get("trace_id") else stable_id(execution_id, 16)
    parent_id = int(context["parent_id"], 16) if context.get("parent_id") else None
    root_id = stable_id(execution_id)
    scope = InstrumentationScope("gcloud.task_execution")
    # 仅网关任务的 create_info 是应用编码，不能据此推断 Agent 或实际启动者。
    gateway_creator = task.create_info if task.create_method in GATEWAY_CREATE_METHODS else None
    caller = context.get("caller") or gateway_creator
    # 共享 MCP 应用无法代表某个具体智能体，保留认证应用供核对。
    agent_expected = (
        context.get("agent")
        or "mcp" in (task.create_method, context.get("source"), context.get("start_source"))
        or any(
            app in {"bkaidev", "bk-aidev"} or app.startswith("ai-") or app in settings.TASK_TRACE_AGENT_APPS
            for app in (caller, context.get("creator_app"), context.get("starter_app"))
            if app
        )
    )
    attrs = {
        "app_code": settings.APP_CODE,
        "async_task.finish_time_ms": int(end.timestamp() * 1000),
        "async_task.id": task.id,
        "async_task.execution_id": execution_id,
        "async_task.root_task_id": task.id,
        "async_task.project_id": task.project_id,
        "async_task.bk_biz_id": task.project.bk_biz_id,
        "async_task.tenant_id": "default",
        "async_task.template_source": task.template_source,
        "async_task.template_id": task.template_id or None,
        "async_task.create_method": task.create_method,
        "async_task.create_source": context.get("source", task.create_method),
        "async_task.creator_app": context.get("creator_app", context.get("caller")) or gateway_creator,
        "async_task.starter_app": context.get("starter_app"),
        "async_task.start_source": context.get("start_source"),
        "caller.app_code": caller,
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
            attributes=BoundedAttributes(
                attributes={k: v for k, v in {**attrs, **fields}.items() if v is not None and v != ""}
            ),
        )

    if collected is None:
        completeness = {}
        attempts = list(collect_attempts(task, completeness, policy))
    else:
        attempts, completeness = collected
    context_reason = None
    if context.get("start_unconfirmed"):
        context_reason = "start_unconfirmed"
    elif task.create_method == "clocked":
        known_source = context.get("source") not in (None, "unknown")
        completeness["async_task.context_complete"] = known_source and context.get("planned_ms") is not None
        if not completeness["async_task.context_complete"]:
            context_reason = "clocked_context_missing"
    if agent_expected:
        identified = bool(context.get("agent") and context.get("executor"))
        completeness["async_task.agent_identified"] = identified
        if not identified:
            context_reason = context_reason or "agent_unidentified"
        elif not context.get("upstream"):
            context_reason = context_reason or "upstream_missing"
    if context_reason:
        completeness["async_task.context_complete"] = False
        if completeness["async_task.data_complete"]:
            completeness.update({"async_task.data_complete": False, "async_task.data_completeness": "unknown"})

    # 仅汇总携带一个固定枚举。已证实的缺口优先，其他问题仍可从计数和上下文字段组合查询。
    if completeness.get("async_task.missing_child_count"):
        reason = "missing_child"
    elif completeness.get("async_task.missing_node_count"):
        reason = "missing_execution"
    elif context_reason:
        reason = context_reason
    elif completeness.get("async_task.unknown_node_count"):
        reason = "node_path_unconfirmed"
    else:
        reason = None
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
    duration = effective_ms(attempts, start, end, policy["excluded"]) if success else 0
    fields = {
        **completeness,
        "async_task.unknown_reason": reason,
        # 上游父 Span 可能已过预聚合窗口，原始汇总仍可直接回查调用方。
        "async_task.upstream_trace_id": context.get("trace_id") if context.get("upstream") else None,
        "async_task.upstream_span_id": context.get("parent_id") if context.get("upstream") else None,
        "async_task.effective_duration_ms": duration,
        "async_task.name": instance.name,
        "async_task.template_name": instance.template.name if instance.template_id else None,
        "async_task.executor": instance.executor,
        "async_task.engine_version": task.engine_ver,
        "async_task.node_count": len(attempts),
        "async_task.url": task.task_url(task.project_id, task.id),
        "async_task.status": "FINISHED" if success else "REVOKED",
        "async_task.duration_ms": round((end - start).total_seconds() * 1000),
        "execute_time": duration // 1000,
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


def export_task(task, context, collected):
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
    exporter = TaskSpanExporter(endpoint=endpoint, timeout=5)
    deadline = time.monotonic() + EXPORT_SECONDS
    try:
        spans = build_spans(task, context, resource, collected)
        while True:
            batch = list(islice(spans, BATCH_SIZE))
            if not batch:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Task trace export budget exhausted")
            if breaker.is_open():
                raise CollectorUnavailable("Task trace circuit open")
            exporter.send_batch(batch, min(5, remaining))
    finally:
        exporter.shutdown()


def report(task):
    if not eligible(task):
        return
    instance = task.pipeline_instance
    if (
        not instance
        or instance.is_expired
        or not instance.execution_snapshot_id
        or not task.project_id
        or not instance.start_time
        or not instance.finish_time
        or not (instance.is_finished or instance.is_revoked)
    ):
        logger.warning("Skipped task trace without completed execution data task=%s", task.pk)
        return

    deadline = time.monotonic() + COLLECT_SECONDS

    def checkpoint():
        if time.monotonic() >= deadline:
            raise TimeoutError("Task trace collection budget exhausted")

    policy = classification_policy()
    completeness = {}
    attempts = list(collect_attempts(task, completeness, policy, checkpoint=checkpoint))
    checkpoint()
    context = read_context(task.extra_info)
    if task.create_method in GATEWAY_CREATE_METHODS and not context.get("start_source"):
        # 短任务可能在启动者回写前归档。仅在此场景重读，不等待、不猜测启动者。
        try:
            task.refresh_from_db(fields=["extra_info"])
        except task.DoesNotExist:
            # 采集期间已归档删除，沿用已知创建方及下方的启动未确认处理。
            pass
        else:
            context = read_context(task.extra_info)
        if not context.get("start_source"):
            context = {"source": task.create_method, "creator_app": context.get("caller"), "start_unconfirmed": True}
    context["classification"] = policy
    try:
        export_task(task, context, (attempts, completeness))
    except CollectorUnavailable:
        if not breaker.is_open():
            breaker.failed()
        raise
    breaker.succeeded()
