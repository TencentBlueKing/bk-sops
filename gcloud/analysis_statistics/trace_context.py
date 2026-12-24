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
from datetime import timedelta

from django.conf import settings
from django.db import DatabaseError, transaction
from django.utils import timezone
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from gcloud.analysis_statistics.models import TaskExecutionTrace
from gcloud.constants import ONETIME, TaskCreateMethod

logger = logging.getLogger("celery")
START_GRACE = timedelta(minutes=2)
GATEWAY_CREATE_METHODS = (TaskCreateMethod.API.value, TaskCreateMethod.MCP.value)


def eligible(task):
    if not settings.TASK_EXECUTION_TRACE_ENABLED or task.is_child_taskflow:
        return False
    method = task.create_method
    return method != TaskCreateMethod.PERIODIC.value and (
        task.template_source == ONETIME or method in GATEWAY_CREATE_METHODS or method == TaskCreateMethod.CLOCKED.value
    )


def request_context(request):
    from gcloud.apigw.decorators import is_mcp_request

    caller = getattr(getattr(request, "app", None), settings.APIGW_MANAGER_APP_CODE_KEY, "") or ""
    source = "mcp" if is_mcp_request(request) else "api"
    context = {"source": source, "caller": caller}
    # 仅信任网关认证后的应用身份。虚拟 MCP 应用不等同于原始智能体。
    agent = settings.TASK_TRACE_AGENT_APPS.get(caller) or (caller if caller.startswith("ai-") else "")
    if agent:
        context.update(agent=agent, executor=request.user.username)
    remote = TraceContextTextMapPropagator().extract(
        {"traceparent": request.META.get("HTTP_TRACEPARENT", "")}, context=Context()
    )
    parent = trace.get_current_span(remote).get_span_context()
    if parent.is_valid:
        context["upstream"] = True
    else:
        parent = trace.get_current_span().get_span_context()
    if parent.is_valid:
        context.update(trace_id=format(parent.trace_id, "032x"), parent_id=format(parent.span_id, "016x"))
    return context


def capture(request=None, *, task=None, clocked=None):
    """创建来源只写一次。Web 预约显式标记，未采集的老预约保持未知。"""
    if not settings.TASK_EXECUTION_TRACE_ENABLED:
        return
    try:
        with transaction.atomic():
            context = request_context(request) if request is not None else {"source": "web"}
            TaskExecutionTrace.objects.create(task=task, clocked=clocked, context=context)
    except Exception:
        logger.exception("Failed to capture task trace context")


def start_options(request, *, task_id=None):
    # 使用 Celery 消息头，兼容仍在消费原参数签名的旧 Worker。
    if settings.TASK_EXECUTION_TRACE_ENABLED:
        try:
            starter = request_context(request)
        except Exception:
            logger.exception("Failed to capture start context")
            return {}
        if task_id is not None:
            # 仅在网关已校验任务、项目和租户后调用。先保护已采集的创建者，防止 Worker
            # 落库失败时短任务抢先把创建者当成启动者。没有记录或队列积压时由 Worker 补写。
            try:
                until = timezone.now() + START_GRACE
                with transaction.atomic():
                    protected = TaskExecutionTrace.objects.filter(
                        task_id=task_id,
                        task__project_id=request.project.id,
                        task__project__tenant_id=request.user.tenant_id,
                        reported_at=None,
                    ).update(starting_until=until)
                if protected:
                    starter["protected_until"] = int(until.timestamp())
            except Exception:
                logger.exception("Failed to reserve task trace start %s", task_id)
        return {"headers": {"sops_start_context": starter}}
    return {}


def mark_starting(task, starter=None):
    """短任务可能先归档后返回启动结果。只标记正在启动，不提前绑定调用方。"""
    if not eligible(task):
        return
    try:
        if starter and starter.get("protected_until", 0) > timezone.now().timestamp() + 90:
            return
        if task.pipeline_instance.is_started:
            return
        until = timezone.now() + START_GRACE
        try:
            with transaction.atomic():
                if TaskExecutionTrace.objects.filter(task=task, reported_at=None).update(starting_until=until):
                    return
        except DatabaseError:
            # 瞬时写入失败时用独立事务补写保护，不重试引擎启动动作。
            logger.warning("Retrying task trace start marker for %s", task.pk, exc_info=True)
        with transaction.atomic():
            row, created = TaskExecutionTrace.objects.select_for_update().get_or_create(
                task=task, defaults={"starting_until": until}
            )
            if not created and not row.reported_at and "starter_app" not in row.context:
                row.starting_until = until
                row.save(update_fields=["starting_until"])
    except Exception:
        logger.exception("Failed to mark task trace start %s", task.pk)


def record_start(task, starter):
    """只有引擎启动成功的请求能够绑定启动者。Agent 身份与上游链路独立判断。"""
    if not starter or not eligible(task):
        return
    try:
        with transaction.atomic():
            record, _ = TaskExecutionTrace.objects.select_for_update().get_or_create(task=task)
            context = record.context
            context.setdefault("source", task.create_method)
            context.setdefault(
                "creator_app",
                context.get("caller") or (task.create_info if task.create_method in GATEWAY_CREATE_METHODS else None),
            )
            # Web 只确认启动来源，保留网关创建者和上游链路。实际执行人由实例记录。
            context["start_source"] = starter.get("source")
            if context["start_source"] != "web":
                context["starter_app"] = starter.get("caller")
            if context["start_source"] != "web" and (starter.get("agent") or not context.get("agent")):
                context["caller"] = starter.get("caller")
                if starter.get("agent"):
                    if not starter.get("upstream") and context.get("agent") != starter["agent"]:
                        # 可沿用创建链路展示调用树，但不能将其当作另一位启动者的上游凭据。
                        context.pop("upstream", None)
                    context.update(agent=starter["agent"], executor=starter["executor"])
                if starter.get("upstream") or not context.get("trace_id"):
                    for key in ("trace_id", "parent_id", "upstream"):
                        if key in starter:
                            context[key] = starter[key]
            record.starting_until = None
            record.save(update_fields=["context", "starting_until"])
    except Exception:
        logger.exception("Failed to record successful task start %s", task.pk)


def bind_clocked_task(clocked, task):
    if not settings.TASK_EXECUTION_TRACE_ENABLED:
        return
    try:
        with transaction.atomic():
            record = TaskExecutionTrace.objects.filter(clocked=clocked).first()
            context = record.context if record else {"source": "unknown"}
            context.update(clocked_id=clocked.pk, planned_ms=int(clocked.plan_start_time.timestamp() * 1000))
            if record:
                record.clocked = None
                record.task = task
                record.context = context
                record.save(update_fields=["clocked", "task", "context"])
            else:
                TaskExecutionTrace.objects.create(task=task, context=context)
    except Exception:
        logger.exception("Failed to transfer scheduled task trace context")


def resolve_clocked_context(task, context):
    """预约绑定写入失败时，只从同项目且反向指向当前任务的预约恢复来源。"""
    if task.create_method != TaskCreateMethod.CLOCKED.value or "clocked_id" in context:
        return context
    from gcloud.clocked_task.models import ClockedTask

    original = {"source": "unknown", **context, "clocked_id": None}
    try:
        clocked_id = int(task.create_info)
    except (ValueError, TypeError):
        return original
    if not 0 < clocked_id < 2**63:
        return original
    clocked = (
        ClockedTask.objects.filter(pk=clocked_id, project_id=task.project_id, task_id=task.pk)
        .only("plan_start_time")
        .first()
    )
    if not clocked:
        return original
    captured = TaskExecutionTrace.objects.filter(clocked=clocked).values_list("context", flat=True).first()
    return {
        **original,
        **(captured or {}),
        "clocked_id": clocked.pk,
        "planned_ms": int(clocked.plan_start_time.timestamp() * 1000),
    }
