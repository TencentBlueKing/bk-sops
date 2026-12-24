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

import json
import logging
import os
import threading
import time
from datetime import timedelta
from hashlib import sha256
from itertools import islice

import grpc
from blueapps.settings import blueapps_settings
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from opentelemetry.attributes import BoundedAttributes
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import SpanContext, SpanKind, Status, StatusCode, TraceFlags

from gcloud.analysis_statistics.execution_nodes import classification_policy, collect_attempts, effective_ms
from gcloud.analysis_statistics.models import TaskExecutionTrace
from gcloud.analysis_statistics.trace_context import (
    GATEWAY_CREATE_METHODS,
    START_GRACE,
    eligible,
    resolve_clocked_context,
)

logger = logging.getLogger("celery")
BATCH_SIZE = 256
CHECKPOINT_BATCHES = 8
LEASE = timedelta(minutes=2)
RENEW_SECONDS = 20
COLLECT_SECONDS = 300
EXPORT_SECONDS = 45
MAX_FAILURES = 8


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
    # 相同的实例和执行记录在补偿重试时必须重用 ID。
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
    if context.get("start_unconfirmed"):
        completeness["async_task.context_complete"] = False
    elif task.create_method == "clocked":
        known_source = context.get("source") not in (None, "unknown")
        completeness["async_task.context_complete"] = known_source and context.get("planned_ms") is not None
    if agent_expected:
        identified = bool(context.get("agent") and context.get("executor"))
        completeness["async_task.agent_identified"] = identified
        if not identified or not context.get("upstream"):
            completeness["async_task.context_complete"] = False
    if not completeness.get("async_task.context_complete", True) and completeness["async_task.data_complete"]:
        completeness.update({"async_task.data_complete": False, "async_task.data_completeness": "unknown"})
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


def export_task(task, record, progress, collected):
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
        spans = build_spans(task, record.context, resource, collected)
        # 按执行记录校验已确认前缀。补报前快照被清理时允许从头重放，防止跳过汇总。
        digest = sha256(f"{endpoint}:{data_id}".encode())
        index = 0
        while True:
            batch = list(islice(spans, BATCH_SIZE))
            if not batch:
                break
            index += 1
            for span in batch:
                digest.update(span.context.trace_id.to_bytes(16, "big"))
                digest.update(span.context.span_id.to_bytes(8, "big"))
                content = [
                    span.parent.span_id if span.parent else None,
                    span.start_time,
                    span.end_time,
                    dict(span.attributes),
                ]
                digest.update(json.dumps(content, sort_keys=True, separators=(",", ":")).encode())
            if index <= record.sent_batches:
                if index == record.sent_batches and digest.hexdigest() != record.batch_digest:
                    progress(0, "")
                    raise RuntimeError("Task trace batch content changed")
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Task trace export budget exhausted")
            if breaker.is_open():
                raise CollectorUnavailable("Task trace circuit open")
            exporter.send_batch(batch, min(5, remaining))
            # 汇总总是最后一条，最后一批由 reported_at 确认。
            if batch[-1].name != "async_task.execution":
                progress(index, digest.hexdigest())
        if index <= record.sent_batches:
            progress(0, "")
            raise RuntimeError("Task trace batch count changed")
    finally:
        exporter.shutdown()


def start_confirmation_deadline(task, record):
    # 成功回写优先于竞争请求的保护标记。预约来源由预约记录确认。
    if "starter_app" in record.context or record.context.get("start_source") == "web":
        return None
    deadline = record.starting_until
    if task.create_method in GATEWAY_CREATE_METHODS and task.pipeline_instance.start_time:
        # 排队期间预写的保护可能已经过期。按实际启动时间兜底，重复投递不会延长等待。
        fallback = task.pipeline_instance.start_time + START_GRACE
        return max(deadline, fallback) if deadline else fallback
    return deadline


def prepare_export(task, record, lease, policy):
    # 节点收集期间启动结果可能刚刚写入。首批发送前持锁读最新归属，并切换到发送租约。
    with transaction.atomic():
        latest = (
            TaskExecutionTrace.objects.select_for_update()
            .filter(pk=record.pk, lease_until=lease, reported_at=None)
            .first()
        )
        now = timezone.now()
        if latest is None or lease <= now:
            raise RuntimeError("Lost task trace lease")
        deadline = start_confirmation_deadline(task, latest)
        if deadline and deadline > now:
            # 取得租约期间新出现的启动保护仍然有效。
            latest.lease_until = None
            latest.next_attempt_at = now + timedelta(seconds=15)
            latest.save(update_fields=["lease_until", "next_attempt_at"])
            return None
        latest.lease_until = latest.next_attempt_at = now + LEASE
        fields = ["lease_until", "next_attempt_at"]
        if "classification" not in latest.context:
            latest.context = {**resolve_clocked_context(task, latest.context), "classification": policy}
            fields.append("context")
        latest.save(update_fields=fields)

    if deadline:
        # 超时后仍导出已知工时。仅调整本次导出副本，保留数据库中的原始创建信息。
        latest.context = {**latest.context, "start_unconfirmed": True}
        for key in ("agent", "executor", "start_source"):
            latest.context.pop(key, None)
    return latest


def report(task, *, force=False):
    if not eligible(task):
        return
    instance = task.pipeline_instance
    if (
        not instance
        or instance.is_expired
        or not instance.execution_snapshot_id
        or not task.project_id
        or (not instance.start_time and (instance.is_finished or instance.is_revoked))
    ):
        TaskExecutionTrace.objects.filter(task=task).update(next_attempt_at=None)
        if force:
            raise ValueError("No execution data available for manual replay")
        logger.warning("No execution data available for task trace %s", task.pk)
        return
    record, _ = TaskExecutionTrace.objects.get_or_create(task=task)
    if record.reported_at:
        return
    now = timezone.now()
    pending = TaskExecutionTrace.objects.filter(pk=record.pk, reported_at__isnull=True)
    # next_attempt_at 同时承担消息丢失后的回查，不能用来阻挡刚投递的消息。
    available = pending.filter(failures=record.failures).filter(Q(lease_until=None) | Q(lease_until__lt=now))
    if not force:
        available = available.filter(failures__lt=MAX_FAILURES).filter(Q(retry_after=None) | Q(retry_after__lte=now))
    else:
        logger.info("Requested manual task trace replay for %s", task.pk)
    deadline = start_confirmation_deadline(task, record)
    if deadline and deadline > now:
        # 启动 Worker 尚未提交最终归属。异常退出时超时释放，避免永久漏报。
        available.update(next_attempt_at=now + timedelta(seconds=15))
        return
    if breaker.is_open():
        if force:
            raise CollectorUnavailable("Task trace circuit open during manual replay")
        available.update(next_attempt_at=now + timedelta(minutes=1))
        return
    # 单条 SQL 阻塞期间无法执行检查点，首次占用覆盖整个收集预算并预留一次续租间隔。
    collect_window = timedelta(seconds=COLLECT_SECONDS + RENEW_SECONDS)
    lease = now + collect_window
    if not available.update(lease_until=lease, next_attempt_at=lease):
        return

    started = time.monotonic()
    renew_at = started + RENEW_SECONDS

    def renew(window, persist=False, **fields):
        nonlocal lease, renew_at
        current = time.monotonic()
        if not persist and current < renew_at:
            return
        now = timezone.now()
        renewed = now + window
        if lease <= now or not pending.filter(lease_until=lease).update(
            lease_until=renewed, next_attempt_at=renewed, **fields
        ):
            raise RuntimeError("Lost task trace lease")
        lease = renewed
        renew_at = current + RENEW_SECONDS

    def checkpoint():
        if time.monotonic() - started >= COLLECT_SECONDS:
            raise TimeoutError("Task trace collection budget exhausted")
        renew(collect_window)

    def progress(index, digest):
        record.sent_batches, record.batch_digest = index, digest
        # 快速导出也定期持久化已确认前缀，限制进程中断时需要重放的范围。
        renew(LEASE, persist=index % CHECKPOINT_BATCHES == 0, sent_batches=index, batch_digest=digest)

    try:
        if not instance.finish_time or not (instance.is_finished or instance.is_revoked):
            raise RuntimeError("Task terminal state is not visible")
        policy = record.context.get("classification") or classification_policy()
        completeness = {}
        attempts = list(collect_attempts(task, completeness, policy, checkpoint=checkpoint))
        checkpoint()
        prepared = prepare_export(task, record, lease, policy)
        if prepared is None:
            return
        record = prepared
        lease = record.lease_until
        renew_at = time.monotonic() + RENEW_SECONDS
        export_task(task, record, progress, (attempts, completeness))
    except Exception as exc:
        if isinstance(exc, CollectorUnavailable) and not breaker.is_open():
            breaker.failed()
        failures = record.failures + 1
        retry_at = None
        if failures < MAX_FAILURES:
            logger.warning(
                "Task trace retry task=%s failures=%s confirmed_batches=%s error=%s",
                task.pk,
                failures,
                record.sent_batches,
                type(exc).__name__,
            )
            retry_at = timezone.now() + timedelta(seconds=min(1800, 30 * 2**failures))
        else:
            logger.error("Task trace requires manual replay: %s", task.pk)
        pending.filter(lease_until=lease).update(
            lease_until=None,
            next_attempt_at=retry_at,
            retry_after=retry_at,
            failures=failures,
            sent_batches=record.sent_batches,
            batch_digest=record.batch_digest,
        )
        raise
    breaker.succeeded()
    confirmed = pending.filter(lease_until=lease).update(
        lease_until=None,
        next_attempt_at=None,
        retry_after=None,
        reported_at=timezone.now(),
        sent_batches=0,
        batch_digest="",
    )
    if not confirmed:
        logger.warning("Task trace acknowledgement lost lease task=%s", task.pk)
