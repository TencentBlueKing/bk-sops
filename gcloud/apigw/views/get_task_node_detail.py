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
from django.views.decorators.http import require_GET

from gcloud import err_code
from gcloud.apigw.decorators import mark_request_whether_is_trust, mcp_apigw, project_inject, return_json_response
from gcloud.apigw.views.utils import logger
from gcloud.core.models import EngineConfig
from gcloud.iam_auth.intercept import iam_intercept
from gcloud.iam_auth.view_interceptors.apigw import TaskViewInterceptor
from gcloud.taskflow3.domains.dispatchers.node import InvalidNodePath, get_node_at_path
from gcloud.taskflow3.models import TaskFlowInstance


@login_exempt
@require_GET
@apigw_require
@mcp_apigw()
@return_json_response
@mark_request_whether_is_trust
@project_inject
@iam_intercept(TaskViewInterceptor())
def get_task_node_detail(request, task_id, project_id):
    """
    @summary: 获取节点输入输出
    @param request:
    @param task_id:
    @param project_id:
    @return:
    """
    project = request.project
    tenant_id = request.user.tenant_id
    try:
        task = TaskFlowInstance.objects.get(id=task_id, project_id=project.id, project__tenant_id=tenant_id)
    except TaskFlowInstance.DoesNotExist:
        message = (
            "[API] get_task_node_detail task[id={task_id}] "
            "of project[project_id={project_id}, biz_id{biz_id}] does not exist".format(
                task_id=task_id, project_id=project.id, biz_id=project.bk_biz_id
            )
        )
        logger.exception(message)
        return {"result": False, "message": message, "code": err_code.CONTENT_NOT_EXIST.code}

    node_id = request.GET.get("node_id")
    component_code = request.GET.get("component_code")
    loop = request.GET.get("loop")

    if loop is not None:
        try:
            loop = int(loop)
        except ValueError:
            return _invalid_params("loop must be a positive integer")
        if loop < 1:
            return _invalid_params("loop must be a positive integer")

    try:
        subprocess_stack = json.loads(request.GET.get("subprocess_stack", "[]"))
    except ValueError:
        return _invalid_params("subprocess_stack is not a valid JSON array")
    if not isinstance(subprocess_stack, list) or any(
        type(item) not in (str, int) or item == "" for item in subprocess_stack
    ):
        return _invalid_params("subprocess_stack must be a list of node IDs")

    try:
        # V1 已执行节点可直接按节点 ID 读取数据。校验显式路径，兼容未传路径的历史请求。
        if task.engine_ver == EngineConfig.ENGINE_VER_V1 and "subprocess_stack" in request.GET:
            get_node_at_path(node_id, task.pipeline_instance.execution_data, subprocess_stack)
        result = task.get_node_detail(
            node_id=node_id,
            username=request.user.username,
            component_code=component_code,
            subprocess_stack=subprocess_stack,
            project_id=project.id,
            loop=loop,
        )
    except InvalidNodePath:
        return _invalid_params("node not found at the specified subprocess_stack")

    if getattr(request, "is_mcp_request", False) and result.get("result"):
        max_histories = _get_max_histories(request)
        histories = result.get("data", {}).get("histories")
        if histories is not None and len(histories) > max_histories:
            result["data"]["histories"] = histories[-max_histories:] if max_histories else []

    return result


def _invalid_params(message):
    return {"result": False, "message": message, "code": err_code.REQUEST_PARAM_INVALID.code}


def _get_max_histories(request):
    try:
        val = int(request.GET.get("max_histories", 3))
        return max(val, 0)
    except (ValueError, TypeError):
        return 3
