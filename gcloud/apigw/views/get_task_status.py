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
from datetime import datetime

from apigw_manager.apigw.decorators import apigw_require
from bamboo_engine import states
from blueapps.account.decorators import login_exempt
from cachetools import TTLCache
from django.views.decorators.http import require_GET
from pipeline.engine.utils import calculate_elapsed_time

from gcloud import err_code
from gcloud.apigw.decorators import (
    compact_apigw_response,
    mark_request_whether_is_trust,
    project_inject,
    return_json_response,
)
from gcloud.apigw.utils import BucketTTLCache, api_bucket_and_key, bucket_cached
from gcloud.apigw.views.utils import logger
from gcloud.iam_auth.intercept import iam_intercept
from gcloud.iam_auth.view_interceptors.apigw import TaskViewInterceptor
from gcloud.taskflow3.domains.dispatchers import TaskCommandDispatcher
from gcloud.taskflow3.models import TaskFlowInstance
from gcloud.taskflow3.utils import add_node_name_to_status_tree, extract_failed_nodes, get_failed_nodes_info
from gcloud.utils.dates import format_datetime


def cache_decisioner(key, value):
    if not value["result"]:
        return False

    if value["data"]["state"] == "CREATED":
        return False

    return True


@login_exempt
@require_GET
@apigw_require
@compact_apigw_response()
@return_json_response
@mark_request_whether_is_trust
@project_inject
@iam_intercept(TaskViewInterceptor())
@bucket_cached(
    BucketTTLCache(TTLCache, {"maxsize": 1024, "ttl": 10}, decisioner=cache_decisioner),
    bucket_and_key_func=api_bucket_and_key,
)
def get_task_status(request, task_id, project_id):
    project = request.project
    subprocess_id = request.GET.get("subprocess_id")
    with_ex_data = request.GET.get("with_ex_data")
    with_failed_node_info = request.GET.get("with_failed_node_info")

    try:
        task = TaskFlowInstance.objects.get(pk=task_id, project_id=project.id, is_deleted=False)
    except Exception as e:
        message = "task[id={task_id}] get status error: {error}".format(task_id=task_id, error=e)
        logger.exception(message)
        return {
            "result": False,
            "message": message,
            "code": err_code.UNKNOWN_ERROR.code,
        }

    dispatcher = TaskCommandDispatcher(
        engine_ver=task.engine_ver,
        taskflow_id=task.id,
        pipeline_instance=task.pipeline_instance,
        project_id=project.id,
    )
    result = dispatcher.get_task_status(subprocess_id=subprocess_id, with_ex_data=with_ex_data)
    if not result["result"]:
        return result

    # add node name
    if "name" not in result["data"] and result["data"].get("children"):
        if task.pipeline_instance.execution_snapshot_id is not None:
            try:
                add_node_name_to_status_tree(task.pipeline_instance.execution_data, result["data"]["children"])
            except Exception as e:
                message = "task[id={task_id}] add node name error: {error}".format(task_id=task_id, error=e)
                logger.exception(message)
                return {
                    "result": False,
                    "message": message,
                    "code": err_code.UNKNOWN_ERROR.code,
                }

    if with_failed_node_info:
        try:
            status_tree = result["data"]
            root_pipeline_id = status_tree.get("id")
            if root_pipeline_id:
                failed_node_ids = extract_failed_nodes(status_tree)
                failed_node_info = get_failed_nodes_info(root_pipeline_id, failed_node_ids)
            else:
                failed_node_info = {}
            result["data"]["failed_node_info"] = failed_node_info
        except Exception as e:
            logger.error(
                "task[id={task_id}] extract failed node info error, get_task_status result: {result}".format(
                    task_id=task_id, result=result
                )
            )
            message = "task[id={task_id}] extract failed node info error: {error}".format(task_id=task_id, error=e)
            logger.exception(message)
            return {
                "result": False,
                "message": message,
                "code": err_code.UNKNOWN_ERROR.code,
            }

    status = result["data"]
    status["name"] = task.name

    # 终止时引擎可能缺少归档时间。根任务的结束时间不能用于子流程。
    if not subprocess_id and status["state"] == states.REVOKED and not status.get("finish_time") and task.finish_time:
        status["finish_time"] = format_datetime(task.finish_time)
        if status.get("start_time"):
            start_time = datetime.strptime(status["start_time"], "%Y-%m-%d %H:%M:%S %z")
            status["elapsed_time"] = calculate_elapsed_time(start_time, task.finish_time.replace(microsecond=0))

    return result
