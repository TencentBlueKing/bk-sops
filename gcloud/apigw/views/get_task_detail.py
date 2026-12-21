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
from cachetools import TTLCache
from django.views.decorators.http import require_GET

from gcloud import err_code
from gcloud.apigw.decorators import mark_request_whether_is_trust, mcp_apigw, project_inject, return_json_response
from gcloud.apigw.serializers import IncludeTaskSerializer
from gcloud.apigw.utils import BucketTTLCache, api_bucket_and_key, bucket_cached
from gcloud.apigw.views.utils import logger
from gcloud.iam_auth.intercept import iam_intercept
from gcloud.iam_auth.view_interceptors.apigw import TaskViewInterceptor
from gcloud.taskflow3.models import TaskFlowInstance
from gcloud.utils.pipeline_tree_trimmer import trim_pipeline_tree
from gcloud.utils.webhook import get_webhook_delivery_history_by_delivery_id


@login_exempt
@require_GET
@apigw_require
@mcp_apigw(
    exclude_responses=["data.task_webhook_history"],
    trim_responses={"pipeline_tree": trim_pipeline_tree},
)
@return_json_response
@mark_request_whether_is_trust
@project_inject
@iam_intercept(TaskViewInterceptor())
def get_task_detail(request, task_id, project_id):
    """
    @summary: 获取任务详细信息
    @param request:
    @param task_id:
    @param project_id:
    @return:
    """
    project = request.project
    tenant_id = request.user.tenant_id
    serializer = IncludeTaskSerializer(data=request.GET)
    if not serializer.is_valid():
        return {"result": False, "message": serializer.errors, "code": err_code.REQUEST_PARAM_INVALID.code}
    include_webhook_history = serializer.validated_data["include_webhook_history"]
    try:
        task = TaskFlowInstance.objects.get(
            id=task_id,
            project_id=project.id,
            project__tenant_id=tenant_id,
            is_deleted=False,
            pipeline_instance__is_expired=False,
        )
    except TaskFlowInstance.DoesNotExist:
        message = (
            "[API] get_task_detail task[id={task_id}] "
            "of project[project_id={project_id}, biz_id{biz_id}] does not exist".format(
                task_id=task_id, project_id=project.id, biz_id=project.bk_biz_id
            )
        )
        logger.exception(message)
        return {"result": False, "message": message, "code": err_code.CONTENT_NOT_EXIST.code}

    return _get_task_detail(request, task, include_webhook_history)


# 每次请求先校验任务可见性，仅缓存详情组装结果。
@bucket_cached(
    BucketTTLCache(TTLCache, {"maxsize": 1024, "ttl": 60}),
    bucket_and_key_func=lambda request, task, include_history: api_bucket_and_key(request, task.id, include_history),
)
def _get_task_detail(request, task, include_webhook_history):
    data = task.get_task_detail()
    if include_webhook_history:
        data["task_webhook_history"] = get_webhook_delivery_history_by_delivery_id(str(task.id))
    return {"result": True, "data": data, "code": err_code.SUCCESS.code}
