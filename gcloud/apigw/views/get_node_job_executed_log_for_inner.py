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
from rest_framework.decorators import api_view
from rest_framework.response import Response

from gcloud import err_code
from gcloud.apigw.decorators import mark_request_whether_is_trust
from gcloud.apigw.views.get_node_job_executed_log import fetch_node_job_executed_log
from gcloud.constants import JobBizScopeType


@login_exempt
@api_view(["GET"])
@apigw_require
@mark_request_whether_is_trust
def get_node_job_executed_log_for_inner(request):
    """
    内部接口，仅限于内部使用，免去用户登录、IAM 鉴权等操作。

    仅允许处于 APIGW 信任名单（is_trust）的应用调用，避免任意网关应用借此
    绕过用户 IAM 校验读取作业平台执行日志（BAC / 信息泄露）
    """
    if not request.is_trust:
        return Response(
            {
                "result": False,
                "message": "you have no permission to call this api.",
                "code": err_code.REQUEST_FORBIDDEN_INVALID.code,
            }
        )

    bk_biz_id = request.query_params.get("bk_biz_id")
    node_id = request.query_params.get("node_id")
    job_scope_type = request.query_params.get("job_scope_type") or JobBizScopeType.BIZ.value
    component_code = request.query_params.get("component_code")
    tenant_id = getattr(request.user, "tenant_id", "")
    return Response(
        fetch_node_job_executed_log(
            node_id,
            bk_biz_id,
            tenant_id,
            username=settings.SYSTEM_USE_API_ACCOUNT,
            component_code=component_code,
            job_scope_type=job_scope_type,
        )
    )
