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


import ujson as json
from apigw_manager.apigw.decorators import apigw_require
from blueapps.account.decorators import login_exempt
from django.conf import settings
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

import env
from gcloud import err_code
from gcloud.analysis_statistics.trace_context import start_options
from gcloud.apigw.decorators import mark_request_whether_is_trust, project_inject, return_json_response
from gcloud.contrib.audit.utils import bk_audit_add_event_on_commit, get_audit_event_kwargs
from gcloud.contrib.operate_record.constants import OperateSource, OperateType, RecordType
from gcloud.contrib.operate_record.decorators import record_operation
from gcloud.core.trace import CallFrom, trace_view
from gcloud.iam_auth import IAMMeta
from gcloud.iam_auth.intercept import iam_intercept
from gcloud.iam_auth.view_interceptors.apigw import TaskOperateInterceptor
from gcloud.taskflow3.celery.tasks import prepare_and_start_task
from gcloud.taskflow3.domains.queues import PrepareAndStartTaskQueueResolver
from gcloud.taskflow3.models import TaskFlowInstance
from gcloud.utils.throttle import check_task_operation_throttle


@login_exempt
@csrf_exempt
@require_POST
@apigw_require
@return_json_response
@mark_request_whether_is_trust
@project_inject
@trace_view(attr_keys=["project_id", "task_id", "action"], call_from=CallFrom.APIGW.value)
@iam_intercept(TaskOperateInterceptor())
@record_operation(RecordType.task.name, OperateType.task_action.name, OperateSource.api.name)
def operate_task(request, task_id, project_id):
    try:
        params = json.loads(request.body)
    except Exception:
        return {"result": False, "message": "invalid json format", "code": err_code.REQUEST_PARAM_INVALID.code}
    action = params.get("action")
    username = request.user.username
    project = request.project
    tenant_id = request.user.tenant_id
    if env.TASK_OPERATION_THROTTLE and not check_task_operation_throttle(project.id, action):
        return {
            "result": False,
            "message": "project id: {} reach the limit of starting tasks".format(project.id),
            "code": err_code.INVALID_OPERATION.code,
        }

    if action == "start":
        if TaskFlowInstance.objects.is_task_started(project_id=project.id, id=task_id, tenant_id=tenant_id):
            return {"result": False, "code": err_code.INVALID_OPERATION.code, "message": "task already started"}

        task = (
            TaskFlowInstance.objects.filter(pk=task_id, project_id=project.id)
            .select_related("pipeline_instance")
            .first()
            if settings.ENABLE_BK_AUDIT
            else None
        )

        queue, routing_key = PrepareAndStartTaskQueueResolver(
            settings.API_TASK_QUEUE_NAME_V2
        ).resolve_task_queue_and_routing_key()

        prepare_and_start_task.apply_async(
            kwargs=dict(task_id=task_id, project_id=project.id, username=username, tenant_id=tenant_id),
            queue=queue,
            routing_key=routing_key,
            **start_options(request, task_id=task_id),
        )
        bk_audit_add_event_on_commit(
            action_id=IAMMeta.TASK_OPERATE_ACTION,
            resource_id=IAMMeta.TASK_RESOURCE,
            instance=task,
            **get_audit_event_kwargs(request),
        )

        return {
            "message": "success",
            "result": True,
            "code": err_code.SUCCESS.code,
        }

    task = TaskFlowInstance.objects.get(
        pk=task_id, project_id=project.id, is_deleted=False, project__tenant_id=tenant_id
    )
    ctx = task.task_action(action, username)
    if ctx.get("result") is True:
        bk_audit_add_event_on_commit(
            action_id=IAMMeta.TASK_OPERATE_ACTION,
            resource_id=IAMMeta.TASK_RESOURCE,
            instance=task,
            **get_audit_event_kwargs(request),
        )
    return ctx
