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

from django.conf import settings
from django.db import transaction
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from gcloud.constants import ONETIME, TaskCreateMethod

logger = logging.getLogger("celery")
CONTEXT_KEY = "_apm_context"
GATEWAY_CREATE_METHODS = (TaskCreateMethod.API.value, TaskCreateMethod.MCP.value)


def _agent_for_app(caller):
    if not isinstance(caller, str) or not caller:
        return ""
    return settings.TASK_TRACE_AGENT_APPS.get(caller) or (caller if caller.startswith("ai-") else "")


def _manual_start_eligible(source, caller, context):
    # CLI 标识和 traceparent 均不能证明 Agent 身份。归档时仍以实际启动应用校验。
    if source == TaskCreateMethod.MCP.value:
        return True
    return (
        source == TaskCreateMethod.API.value
        and bool(context.get("agent") and context.get("executor"))
        and context["agent"] == _agent_for_app(caller)
    )


def eligible(task, starter=None):
    if not settings.TASK_EXECUTION_TRACE_ENABLED or task.is_child_taskflow:
        return False
    method = task.create_method
    if method == TaskCreateMethod.APP.value:
        onetime = task.template_source == ONETIME
        if starter is not None:
            if onetime:
                return True
            return isinstance(starter, dict) and _manual_start_eligible(
                starter.get("source"), starter.get("caller"), starter
            )
        # 普通页面任务无需反序列化业务参数。
        if CONTEXT_KEY not in (task.extra_info or ""):
            return onetime
        context = read_context(task.extra_info)
        # 手动模板任务必须能确认启动归属。保留不带启动标记的一次性任务原有采集范围。
        if onetime and "start_tree_id" not in context:
            return True
        tree_id = context.get("start_tree_id")
        if not tree_id or tree_id != task.pipeline_instance.tree_info_id:
            return False
        return onetime or _manual_start_eligible(context.get("start_source"), context.get("starter_app"), context)
    return method != TaskCreateMethod.PERIODIC.value and (
        task.template_source == ONETIME or method in GATEWAY_CREATE_METHODS or method == TaskCreateMethod.CLOCKED.value
    )


def request_context(request):
    from gcloud.apigw.decorators import is_mcp_request

    caller = getattr(getattr(request, "app", None), settings.APIGW_MANAGER_APP_CODE_KEY, "") or ""
    source = "mcp" if is_mcp_request(request) else "api"
    context = {"source": source, "caller": caller}
    # 仅信任网关认证后的应用身份。虚拟 MCP 应用不等同于原始智能体。
    agent = _agent_for_app(caller)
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


def capture(request=None):
    """只从认证请求生成内部上下文，随业务记录一同创建。"""
    if not settings.TASK_EXECUTION_TRACE_ENABLED:
        return {}
    try:
        return {CONTEXT_KEY: request_context(request) if request is not None else {"source": "web"}}
    except Exception:
        logger.exception("Failed to capture task trace context")
        return {}


def start_options(request, captured=None):
    starter = (capture(request) if captured is None else captured).get(CONTEXT_KEY)
    return {"headers": {"sops_start_context": starter}} if starter else {}


def read_context(extra_info):
    try:
        data = json.loads(extra_info) if extra_info else {}
    except (TypeError, ValueError):
        return {}
    context = data.get(CONTEXT_KEY) if isinstance(data, dict) else None
    return context if isinstance(context, dict) else {}


def without_trace_context(value):
    if not value:
        return value
    try:
        data = json.loads(value)
    except (ValueError, TypeError):
        return value
    if not isinstance(data, dict) or CONTEXT_KEY not in data:
        return value
    data.pop(CONTEXT_KEY)
    return json.dumps(data, separators=(",", ":")) if data else None


def record_start(task, starter, *, start_tree_id=None):
    """仅实际取得启动权的请求可合并归属，不覆盖并发写入的业务字段。"""
    if not starter or not eligible(task, starter):
        return
    try:
        extra = json.loads(task.extra_info) if task.extra_info else {}
        if not isinstance(extra, dict):
            return
        if start_tree_id is not None:
            # 手动创建没有网关创建者，重试不得合并上次失败的 Agent 或上游 Trace。
            extra[CONTEXT_KEY] = {"start_tree_id": start_tree_id}
        context = extra.setdefault(CONTEXT_KEY, {})
        context.setdefault("source", task.create_method)
        context.setdefault(
            "creator_app",
            context.get("caller") or (task.create_info if task.create_method in GATEWAY_CREATE_METHODS else None),
        )
        context["start_source"] = starter["source"]
        if starter["source"] != "web":
            context["starter_app"] = starter.get("caller")
            if starter.get("agent") or not context.get("agent"):
                context["caller"] = starter.get("caller")
                if starter.get("agent"):
                    if not starter.get("upstream") and context.get("agent") != starter["agent"]:
                        context.pop("upstream", None)
                    context.update(agent=starter["agent"], executor=starter["executor"])
                if starter.get("upstream") or not context.get("trace_id"):
                    for key in ("trace_id", "parent_id", "upstream"):
                        if key in starter:
                            context[key] = starter[key]
        updated = json.dumps(extra, separators=(",", ":"))
        # QuerySet.update 不触发任务保存信号。通过旧值比较避免并发覆盖。
        from gcloud.taskflow3.models import TaskFlowInstance

        with transaction.atomic():
            if TaskFlowInstance.objects.filter(pk=task.pk, extra_info=task.extra_info).update(extra_info=updated):
                task.extra_info = updated
            else:
                logger.warning("Skipped concurrent task trace update for %s", task.pk)
    except Exception:
        logger.exception("Failed to record task start %s", task.pk)


def record_manual_start(task, starter, tree_id):
    """引擎可能在 run_pipeline 返回前完成归档，须在下发前记录启动方。"""
    try:
        previous = task.extra_info
        record_start(task, starter, start_tree_id=tree_id)
        written = task.extra_info
    except Exception:
        logger.exception("Failed to prepare manual task trace for %s", task.pk)
        return None
    if written == previous:
        return None

    def rollback():
        # 在释放启动权前撤销本次写入，避免重试沿用失败请求的链路。
        try:
            with transaction.atomic():
                rows = type(task).objects.filter(pk=task.pk)
                if rows.filter(extra_info=written).update(extra_info=previous):
                    task.extra_info = previous
                    return
                # 业务字段有并发修改时只撤回本次上下文，绝不覆盖新业务值或其他启动方。
                current = rows.values_list("extra_info", flat=True).first()
                if read_context(current) != read_context(written):
                    return
                restored = without_trace_context(current)
                if rows.filter(extra_info=current).update(extra_info=restored):
                    task.extra_info = restored
        except Exception:
            logger.exception("Failed to roll back task start trace for %s", task.pk)

    return rollback


def clocked_extra_info(clocked, message):
    if not settings.TASK_EXECUTION_TRACE_ENABLED:
        return {}
    context = message.get(CONTEXT_KEY)
    if not isinstance(context, dict):
        context = {"source": "unknown"}
    context = dict(context, clocked_id=clocked.pk, planned_ms=int(clocked.plan_start_time.timestamp() * 1000))
    return {"extra_info": json.dumps({CONTEXT_KEY: context}, separators=(",", ":"))}


def resolve_clocked_context(task, context):
    """旧任务缺少上下文时，仅从同项目且指向该任务的预约读取计划时间。"""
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
    return {
        **original,
        "clocked_id": clocked.pk,
        "planned_ms": int(clocked.plan_start_time.timestamp() * 1000),
    }
