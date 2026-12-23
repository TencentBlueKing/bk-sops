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
from django.views.decorators.http import require_GET

from gcloud import err_code
from gcloud.apigw.decorators import (
    compact_apigw_response,
    mark_request_whether_is_trust,
    project_inject,
    return_json_response,
    timezone_inject,
)
from gcloud.apigw.serializers import IncludeTemplateSerializer
from gcloud.apigw.views.utils import format_template_list_data
from gcloud.common_template.models import CommonTemplate
from gcloud.constants import NON_COMMON_TEMPLATE_TYPES, PROJECT
from gcloud.iam_auth.conf import COMMON_FLOW_ACTIONS, FLOW_ACTIONS, IAMMeta
from gcloud.iam_auth.intercept import iam_intercept
from gcloud.iam_auth.utils import (
    filter_common_flow_actions,
    get_common_flow_allowed_actions_for_user_and_project,
    get_flow_allowed_actions_for_user,
)
from gcloud.iam_auth.view_interceptors.apigw import ProjectViewInterceptor
from gcloud.label.models import TemplateLabelRelation
from gcloud.tasktmpl3.models import TaskTemplate


@login_exempt
@require_GET
@apigw_require
@compact_apigw_response(exclude_fields=["data.auth_actions"])
@return_json_response
@mark_request_whether_is_trust
@project_inject
@timezone_inject
@iam_intercept(ProjectViewInterceptor())
def get_template_list(request, project_id):
    template_source = request.GET.get("template_source", PROJECT)
    id_in = request.GET.get("id_in", None)
    name_keyword = request.GET.get("name_keyword", None)
    tenant_id = request.user.tenant_id
    serializer = IncludeTemplateSerializer(data=request.GET)
    if not serializer.is_valid():
        return {"result": False, "message": serializer.errors, "code": err_code.REQUEST_PARAM_INVALID.code}
    include_labels = serializer.validated_data["include_labels"]
    include_executor_proxy = serializer.validated_data["include_executor_proxy"]
    include_notify = serializer.validated_data["include_notify"]

    if id_in:
        try:
            id_in = [int(item) for item in id_in.split(",")]
        except ValueError:
            return {
                "result": False,
                "message": "id_in must be a comma-separated list of integers",
                "code": err_code.REQUEST_PARAM_INVALID.code,
            }

    filter_kwargs = dict(is_deleted=False)
    if id_in:
        filter_kwargs["id__in"] = id_in
    if name_keyword and name_keyword != "":
        filter_kwargs["pipeline_template__name__icontains"] = name_keyword

    project = request.project
    if template_source in NON_COMMON_TEMPLATE_TYPES:
        filter_kwargs["project_id"] = project.id
        templates = TaskTemplate.objects.select_related("pipeline_template").filter(**filter_kwargs)
    else:
        templates = (
            CommonTemplate.objects.visible_to(tenant_id).select_related("pipeline_template").filter(**filter_kwargs)
        )
        templates = [
            template
            for template in templates
            if CommonTemplate.objects.check_template_project_scope(str(project.id), template)["result"]
        ]

    template_list, template_id_list = format_template_list_data(
        templates,
        project,
        return_id_list=True,
        tz=request.tz,
        include_executor_proxy=include_executor_proxy,
        include_notify=include_notify,
    )
    template_labels = {}
    if include_labels:
        template_labels = TemplateLabelRelation.objects.fetch_templates_labels(template_id_list)
    # 注入用户有权限的actions
    if template_source in NON_COMMON_TEMPLATE_TYPES:
        flow_allowed_actions = get_flow_allowed_actions_for_user(
            request.user.username,
            [action for action in FLOW_ACTIONS if action != IAMMeta.FLOW_CREATE_ACTION],
            template_id_list,
            tenant_id,
        )
    else:
        flow_allowed_actions = get_common_flow_allowed_actions_for_user_and_project(
            request.user.username,
            [action for action in COMMON_FLOW_ACTIONS if action != IAMMeta.COMMON_FLOW_CREATE_ACTION],
            template_id_list,
            tenant_id=tenant_id,
            project_id=project.id,
        )
    for template, template_info in zip(templates, template_list):
        template_id = template_info["id"]
        template_info.setdefault("auth_actions", [])
        if include_labels and template_source in NON_COMMON_TEMPLATE_TYPES:
            template_info["labels"] = template_labels.get(template_id, [])
        for action, allowed in flow_allowed_actions.get(str(template_id), {}).items():
            if allowed and (template_source in NON_COMMON_TEMPLATE_TYPES or action in COMMON_FLOW_ACTIONS):
                template_info["auth_actions"].append(action)
        if template_source not in NON_COMMON_TEMPLATE_TYPES:
            template_info["auth_actions"] = filter_common_flow_actions(
                template, tenant_id, template_info["auth_actions"]
            )

    return {"result": True, "data": template_list, "code": err_code.SUCCESS.code}
