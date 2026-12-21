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

from django.conf import settings
from django.db import transaction
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from gcloud.analysis_statistics.models import TaskExecutionTrace
from gcloud.constants import ONETIME, TaskCreateMethod

logger = logging.getLogger("celery")


def eligible(task):
    if not settings.TASK_EXECUTION_TRACE_ENABLED or task.is_child_taskflow:
        return False
    method = task.create_method
    return method != TaskCreateMethod.PERIODIC.value and (
        task.template_source == ONETIME
        or method in {TaskCreateMethod.API.value, TaskCreateMethod.MCP.value, TaskCreateMethod.CLOCKED.value}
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


def capture(request, *, task=None, clocked=None, start_id=None):
    """在网关鉴权成功后调用。独立保存，不改动任务参数或可见的 API 字段。"""
    if not settings.TASK_EXECUTION_TRACE_ENABLED:
        return
    try:
        with transaction.atomic():
            context = request_context(request)
            if start_id is not None:
                from gcloud.taskflow3.models import TaskFlowInstance

                task = TaskFlowInstance.objects.filter(
                    pk=start_id,
                    project_id=request.project.id,
                    project__tenant_id=request.user.tenant_id,
                    pipeline_instance__is_started=False,
                ).first()
                if not task or not eligible(task):
                    return
                record = TaskExecutionTrace.objects.select_for_update().filter(task=task).first()
                if record:
                    # 启动请求无上游时保留创建链路，也不让普通 API 覆盖 Agent 归属。
                    if not context.get("upstream") or (record.context.get("agent") and not context.get("agent")):
                        return
                    record.context = {
                        **record.context,
                        **context,
                        "source": record.context["source"],
                        "creator_app": record.context.get("caller"),
                    }
                    record.save(update_fields=["context"])
                    return
            TaskExecutionTrace.objects.create(task=task, clocked=clocked, context=context)
    except Exception:
        logger.exception("Failed to capture task trace context")


def bind_clocked_task(clocked, task):
    if not settings.TASK_EXECUTION_TRACE_ENABLED:
        return
    try:
        with transaction.atomic():
            record = TaskExecutionTrace.objects.filter(clocked=clocked).first()
            context = record.context if record else {"source": "web"}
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
