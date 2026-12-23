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

from apigw_manager.apigw.decorators import apigw_require
from bamboo_engine import exceptions as bamboo_exceptions
from blueapps.account.decorators import login_exempt
from pipeline.eri.runtime import BambooDjangoRuntime
from requests.exceptions import RequestException
from rest_framework.decorators import api_view
from rest_framework.response import Response

from gcloud.apigw.decorators import compact_apigw_response, mark_request_whether_is_trust, project_inject
from gcloud.apigw.log_auth import get_execution_data_for_node, get_taskflow_for_log, validate_task_node
from gcloud.conf import settings
from gcloud.constants import JobBizScopeType
from gcloud.exceptions import APIError
from gcloud.iam_auth.intercept import iam_intercept
from gcloud.iam_auth.view_interceptors.apigw import ProjectViewInterceptor, TaskViewInterceptor
from packages.bkapi.jobv3_cloud.shortcuts import get_client_by_username
from pipeline_plugins.components.collections.sites.open.job.base import get_job_instance_log
from pipeline_plugins.components.utils import has_biz_set

node_logger = logging.getLogger("root")

JOB_INST_ID_MAP = {
    "job_fast_execute_script": "快速执行脚本",
    "job_local_content_upload": "本地文本框内容上传",
    "job_execute_task": "执行作业",
    "all_biz_job_fast_execute_script": "业务集快速执行脚本",
    "all_biz_execute_job_plan": "业务集执行作业",
    "job_cc_execute_script": "CC脚本执行",
}

JOB_INST_ID_IN_LIST_MAP = {
    "job_fast_push_file": "快速分发文件",
    "job_push_local_files": "分发本地文件",
    "all_biz_job_fast_push_file": "业务集快速分发文件",
}


def _get_job_scope(tenant_id, inputs, bk_biz_id):
    # 业务集执行作业将业务选择保存在配置中，脚本和文件分发则直接保存在节点输入中。
    config = inputs.get("all_biz_job_config")
    scope_id = inputs.get("all_biz_cc_id") or (config.get("all_biz_cc_id") if isinstance(config, dict) else None)
    if not scope_id:
        return inputs.get("biz_cc_id") or bk_biz_id, JobBizScopeType.BIZ.value

    scope_type = JobBizScopeType.BIZ_SET if has_biz_set(tenant_id, int(scope_id)) else JobBizScopeType.BIZ
    return scope_id, scope_type.value


def fetch_node_job_executed_log(
    node_id,
    bk_biz_id,
    tenant_id,
    target_ip=None,
    *,
    username,
    component_code=None,
    job_scope_type=None,
    execution_data=None,
):
    """获取节点JOB执行日志的核心逻辑，供内外接口共用"""
    if execution_data is None:
        runtime = BambooDjangoRuntime()
        try:
            execution_data = runtime.get_execution_data(node_id=node_id)
        except bamboo_exceptions.NotFoundError:
            node_logger.warning("execution data not found for node_id: %s", node_id)
            return {
                "result": False,
                "message": "execution data not found for node_id: {}".format(node_id),
                "logs": "",
            }

    # 仅内部接口传入插件代码做校验，外部调用兼容历史插件，直接读取节点输出。
    if component_code and component_code not in JOB_INST_ID_MAP and component_code not in JOB_INST_ID_IN_LIST_MAP:
        return {"result": False, "message": "component code not found: {}".format(component_code), "logs": ""}

    outputs = execution_data.outputs or {}
    # 新版文件分发插件输出 job_instance_id_list，兼容旧列表字段及单实例插件。
    instance_ids = outputs.get("job_instance_id_list") or outputs.get("job_inst_id_list")
    if not instance_ids and outputs.get("job_inst_id"):
        instance_ids = [outputs["job_inst_id"]]
    if not isinstance(instance_ids, list) or not instance_ids or not all(instance_ids):
        return {"result": False, "message": "job instance not found in node outputs", "logs": ""}

    # 内部接口传入完整的业务 ID 和作用域，只有外部接口需要从节点执行数据解析。
    if job_scope_type is None:
        try:
            bk_biz_id, job_scope_type = _get_job_scope(tenant_id, execution_data.inputs or {}, bk_biz_id)
        except (APIError, RequestException, ValueError, TypeError):
            node_logger.exception("get biz set info failed for node %s", node_id)
            return {"result": False, "message": "get biz set info failed", "logs": ""}

    client = get_client_by_username(username, stage=settings.BK_APIGW_STAGE_NAME)
    logs = []
    matched_target_ip = False
    for instance_id in instance_ids:
        try:
            result = get_job_instance_log(
                tenant_id,
                client,
                node_logger,
                instance_id,
                bk_biz_id,
                target_ip,
                job_scope_type,
                for_node_log=True,
            )
        except (RequestException, APIError):
            node_logger.exception("get JOB log failed for node %s, instance %s", node_id, instance_id)
            return {"result": False, "message": "get job instance log failed", "logs": ""}
        if not result["result"]:
            return {"result": False, "message": result["message"], "logs": ""}
        if result.get("matched_target_ip"):
            matched_target_ip = True
        if result["data"]:
            logs.append(result["data"])

    if target_ip and not matched_target_ip:
        return {"result": False, "message": "target IP not found in job instances", "logs": ""}
    return {"result": True, "message": "success", "logs": "\n".join(logs)}


@login_exempt
@api_view(["GET"])
@apigw_require
@compact_apigw_response()
@mark_request_whether_is_trust
@project_inject
@iam_intercept(ProjectViewInterceptor())
@iam_intercept(TaskViewInterceptor())
def get_node_job_executed_log(request, task_id, project_id):
    project = request.project
    taskflow, error_response = get_taskflow_for_log("get_node_job_executed_log", task_id, project)
    if error_response is not None:
        return error_response

    node_id = request.GET.get("node_id")
    target_ip = request.GET.get("target_ip")
    error_response = validate_task_node("get_node_job_executed_log", taskflow, node_id)
    if error_response is not None:
        return error_response

    execution_data, error_response = get_execution_data_for_node("get_node_job_executed_log", node_id)
    if error_response is not None:
        return error_response

    return Response(
        fetch_node_job_executed_log(
            node_id,
            project.bk_biz_id,
            request.user.tenant_id,
            target_ip,
            username=request.user.username,
            execution_data=execution_data,
        )
    )
