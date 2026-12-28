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

from apigw_manager.apigw.decorators import apigw_require
from blueapps.account.decorators import login_exempt
from django.conf import settings
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET

from gcloud import err_code
from gcloud.analysis_statistics.models import TaskflowExecutedNodeStatistics
from gcloud.apigw.decorators import mark_request_whether_is_trust, project_inject, return_json_response
from gcloud.apigw.utils import parse_subprocess_stack
from gcloud.core.apis.drf.serilaziers import NodeExecutionRecordResponseSerializer
from gcloud.iam_auth.intercept import iam_intercept
from gcloud.iam_auth.view_interceptors.apigw import TaskViewInterceptor
from gcloud.taskflow3.domains.dispatchers.node import InvalidNodePath
from gcloud.taskflow3.models import TaskFlowInstance


@login_exempt
@csrf_exempt
@require_GET
@apigw_require
@return_json_response
@mark_request_whether_is_trust
@project_inject
@iam_intercept(TaskViewInterceptor())
def get_task_node_data(request, task_id, project_id):
    project = request.project
    tenant_id = request.user.tenant_id
    task = TaskFlowInstance.objects.get(id=task_id, project_id=project.id, project__tenant_id=tenant_id)

    node_id = request.GET.get("node_id")
    component_code = request.GET.get("component_code")
    loop = request.GET.get("loop")
    template_node_id = request.GET.get("template_node_id")

    try:
        subprocess_stack = parse_subprocess_stack(request.GET.get("subprocess_stack", "[]"))
    except ValueError as exc:
        return {"result": False, "message": str(exc), "code": err_code.REQUEST_PARAM_INVALID.code}

    try:
        data = task.get_node_data(node_id, request.user.username, component_code, subprocess_stack, loop)
    except InvalidNodePath:
        return {
            "result": False,
            "message": "node not found at the specified subprocess_stack",
            "code": err_code.REQUEST_PARAM_INVALID.code,
        }

    if data["result"] and template_node_id:
        execution_time_data = (
            TaskflowExecutedNodeStatistics.objects.filter(
                template_node_id=template_node_id, status=True, is_skip=False, task_template_id=task.template_id
            )
            .order_by("-archived_time")
            .values("archived_time", "elapsed_time")
        )[: settings.MAX_RECORDED_NODE_EXECUTION_TIMES]
        serializer = NodeExecutionRecordResponseSerializer(data={"execution_time": execution_time_data})
        serializer.is_valid()
        data["data"].update(serializer.validated_data)

    return {
        "result": data["result"],
        "data": data["data"],
        "message": data["message"],
        "code": err_code.SUCCESS.code if data["result"] else err_code.UNKNOWN_ERROR.code,
    }
