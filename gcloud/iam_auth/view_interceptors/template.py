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

from gcloud.core.models import Project
from gcloud.iam_auth import IAMMeta, get_iam_client, res_factory
from gcloud.iam_auth.creator import get_flow_creator_ids, is_flow_creator
from gcloud.iam_auth.exceptions import AuthFailedException, MultiAuthFailedException
from gcloud.iam_auth.intercept import ViewInterceptor
from gcloud.iam_auth.models import Action, Request, Subject
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.template_base.utils import read_template_data_file
from gcloud.utils.strings import string_to_boolean


class TaskTemplateViewInterceptor(ViewInterceptor):
    def process(self, request, *args, **kwargs):
        template_id = request.GET.get("template_id")
        tenant_id = request.user.tenant_id
        if is_flow_creator(
            request.user.username,
            tenant_id,
            template_id,
            project_id=request.GET.get("project_id") or kwargs.get("project_id"),
        ):
            return
        subject = Subject("user", request.user.username)
        action = Action(IAMMeta.FLOW_VIEW_ACTION)
        resources = res_factory.resources_for_flow(template_id, tenant_id)
        request = Request(IAMMeta.SYSTEM_ID, subject, action, resources, {})
        iam = get_iam_client(tenant_id)
        allowed = iam.is_allowed(request)

        if not allowed:
            raise AuthFailedException(IAMMeta.SYSTEM_ID, subject, action, resources)


class FormInterceptor(TaskTemplateViewInterceptor):
    pass


class ParentsInterceptor(TaskTemplateViewInterceptor):
    pass


class FetchPipelineTreeInterceptor(TaskTemplateViewInterceptor):
    pass


class BatchFormInterceptor(ViewInterceptor):
    def process(self, request, *args, **kwargs):
        data = request.data
        template_list = data["templates"]
        tenant_id = request.user.tenant_id
        subject = Subject("user", request.user.username)
        action = Action(IAMMeta.FLOW_VIEW_ACTION)
        template_ids = [template["id"] for template in template_list]
        if not template_ids:
            raise MultiAuthFailedException(IAMMeta.SYSTEM_ID, subject, action, [])
        creator_ids = get_flow_creator_ids(
            request.user.username,
            tenant_id,
            template_ids,
            project_id=data.get("project_id") or kwargs.get("project_id"),
        )
        template_ids = [template_id for template_id in template_ids if str(template_id) not in creator_ids]
        if not template_ids:
            return
        requested_ids = {str(template_id) for template_id in template_ids}
        resources_list = res_factory.resources_list_for_flows(template_ids, tenant_id)
        resources_map = {str(resources[0].id): resources for resources in resources_list}
        if not resources_list or not requested_ids.issubset(resources_map.keys()):
            raise MultiAuthFailedException(IAMMeta.SYSTEM_ID, subject, action, resources_list)

        iam = get_iam_client(tenant_id)

        iam_request = Request(IAMMeta.SYSTEM_ID, subject, action, [], {})
        result = iam.batch_is_allowed(iam_request, resources_list)

        if not result:
            raise MultiAuthFailedException(IAMMeta.SYSTEM_ID, subject, action, resources_list)

        not_allowed_list = [resources for tid, resources in resources_map.items() if not result.get(tid)]

        if not_allowed_list:
            raise MultiAuthFailedException(IAMMeta.SYSTEM_ID, subject, action, not_allowed_list)


class ExportInterceptor(ViewInterceptor):
    def process(self, request, *args, **kwargs):
        data = request.data
        template_id_list = data["template_id_list"]
        tenant_id = request.user.tenant_id
        subject = Subject("user", request.user.username)
        action = Action(IAMMeta.FLOW_VIEW_ACTION)
        if not template_id_list:
            if data.get("is_full"):
                return
            raise MultiAuthFailedException(IAMMeta.SYSTEM_ID, subject, action, [])
        creator_ids = get_flow_creator_ids(
            request.user.username,
            tenant_id,
            template_id_list,
            project_id=data.get("project_id") or kwargs.get("project_id"),
        )
        template_id_list = [template_id for template_id in template_id_list if str(template_id) not in creator_ids]
        if not template_id_list:
            return
        requested_ids = {str(template_id) for template_id in template_id_list}
        resources_list = res_factory.resources_list_for_flows(template_id_list, tenant_id)
        resources_map = {str(resources[0].id): resources for resources in resources_list}
        if not resources_list or not requested_ids.issubset(resources_map.keys()):
            raise MultiAuthFailedException(IAMMeta.SYSTEM_ID, subject, action, resources_list)

        iam = get_iam_client(tenant_id)

        iam_request = Request(IAMMeta.SYSTEM_ID, subject, action, [], {})
        result = iam.batch_is_allowed(iam_request, resources_list)

        if not result:
            raise MultiAuthFailedException(IAMMeta.SYSTEM_ID, subject, action, resources_list)

        not_allowed_list = [resources for tid, resources in resources_map.items() if not result.get(tid)]

        if not_allowed_list:
            raise MultiAuthFailedException(IAMMeta.SYSTEM_ID, subject, action, not_allowed_list)


class ImportInterceptor(ViewInterceptor):
    def process(self, request, *args, **kwargs):
        project_id = kwargs["project_id"]
        tenant_id = request.user.tenant_id
        iam = get_iam_client(tenant_id)
        templates_data = read_template_data_file(request.FILES["data_file"])["data"]["template_data"]
        request.FILES["data_file"].seek(0)
        override = string_to_boolean(request.POST["override"])

        check_info = TaskTemplate.objects.import_operation_check(templates_data, project_id)

        subject = Subject("user", request.user.username)

        create_action = Action(IAMMeta.FLOW_CREATE_ACTION)
        project_resources = res_factory.resources_for_project(project_id, tenant_id)
        create_request = Request(IAMMeta.SYSTEM_ID, subject, create_action, project_resources, {})

        # check flow create permission
        if not override:
            allowed = iam.is_allowed(create_request)

            if not allowed:
                raise AuthFailedException(IAMMeta.SYSTEM_ID, subject, create_action, project_resources)

        else:

            # check flow create permission
            if len(check_info["new_template"]) != len(check_info["override_template"]):
                allowed = iam.is_allowed(create_request)

                if not allowed:
                    raise AuthFailedException(IAMMeta.SYSTEM_ID, subject, create_action, project_resources)

            # check flow edit permission
            if check_info["override_template"]:
                tids = [template_info["id"] for template_info in check_info["override_template"]]
                requested_ids = {str(tid) for tid in tids}
                edit_action = Action(IAMMeta.FLOW_EDIT_ACTION)

                resources_list = res_factory.resources_list_for_flows(tids, tenant_id)
                resources_map = {str(resources[0].id): resources for resources in resources_list}

                if not resources_list or not requested_ids.issubset(resources_map.keys()):
                    raise MultiAuthFailedException(IAMMeta.SYSTEM_ID, subject, edit_action, resources_list)

                edit_request = Request(IAMMeta.SYSTEM_ID, subject, edit_action, [], {})
                result = iam.batch_is_allowed(edit_request, resources_list)
                if not result:
                    raise MultiAuthFailedException(IAMMeta.SYSTEM_ID, subject, edit_action, resources_list)

                not_allowed_list = [resources for tid, resources in resources_map.items() if not result.get(tid)]

                if not_allowed_list:
                    raise MultiAuthFailedException(IAMMeta.SYSTEM_ID, subject, edit_action, not_allowed_list)

        # 写入时复用本次请求已鉴权的清单，避免重新查询后把新建变成覆盖。
        request.dat_import_check = check_info


class AgentGenerateProcessInterceptor(ViewInterceptor):
    def process(self, request, *args, **kwargs):
        data = json.loads(request.body)
        project_id = data.get("project_id")
        tenant_id = request.user.tenant_id

        subject = Subject("user", request.user.username)
        action = Action(IAMMeta.FLOW_CREATE_ACTION)
        resources = res_factory.resources_for_project(project_id, tenant_id)
        iam_request = Request(IAMMeta.SYSTEM_ID, subject, action, resources, {})

        iam = get_iam_client(tenant_id)
        if not iam.is_allowed(iam_request):
            raise AuthFailedException(IAMMeta.SYSTEM_ID, subject, action, resources)


class ConstantPreviewInterceptor(ViewInterceptor):
    """变量预览接口(get_constant_preview_result)的项目级 IAM 校验。

    该接口接收前端传入的任意 constants 并在 web 进程内做 Mako 渲染，历史上仅有
    @require_POST、无任何权限校验，导致任意登录用户即可触发渲染(叠加 Mako 模板注入
    时构成 RCE/越权)。这里按前端实际传参补齐鉴权:

    * 普通项目流程: 请求体 ``extra_data.project_id`` 存在 -> 校验该项目 FLOW_CREATE;
    * 公共流程: 无 project_id -> 校验系统级 COMMON_FLOW_CREATE。

    请求体非法或项目不存在时统一按鉴权失败(403)处理, 避免抛 500 形成探测面。
    """

    def process(self, request, *args, **kwargs):
        tenant_id = request.user.tenant_id
        tenant_iam = get_iam_client(tenant_id)
        subject = Subject("user", request.user.username)

        try:
            data = json.loads(request.body)
            extra_data = data.get("extra_data") or {}
            project_id = extra_data.get("project_id")
        except (ValueError, TypeError, AttributeError):
            action = Action(IAMMeta.COMMON_FLOW_CREATE_ACTION)
            raise AuthFailedException(IAMMeta.SYSTEM_ID, subject, action, [])

        if project_id:
            action = Action(IAMMeta.FLOW_CREATE_ACTION)
            try:
                resources = res_factory.resources_for_project(project_id, tenant_id)
            except Project.DoesNotExist:
                raise AuthFailedException(IAMMeta.SYSTEM_ID, subject, action, [])
            iam_request = Request(IAMMeta.SYSTEM_ID, subject, action, resources, {})
            if not tenant_iam.is_allowed(iam_request):
                raise AuthFailedException(IAMMeta.SYSTEM_ID, subject, action, resources)
            return

        # 公共流程(无 project_id): 系统级 COMMON_FLOW_CREATE
        action = Action(IAMMeta.COMMON_FLOW_CREATE_ACTION)
        iam_request = Request(IAMMeta.SYSTEM_ID, subject, action, [], {})
        if not tenant_iam.is_allowed(iam_request):
            raise AuthFailedException(IAMMeta.SYSTEM_ID, subject, action, [])


class AgentBeautifyTemplateLayoutInterceptor(ViewInterceptor):
    def process(self, request, *args, **kwargs):
        tenant_id = request.user.tenant_id
        template_id = request.GET.get("template_id")
        if is_flow_creator(
            request.user.username,
            tenant_id,
            template_id,
            project_id=request.GET.get("project_id") or kwargs.get("project_id"),
        ):
            return
        iam = get_iam_client(tenant_id)
        subject = Subject("user", request.user.username)
        action = Action(IAMMeta.FLOW_VIEW_ACTION)

        resources = res_factory.resources_for_flow(template_id, tenant_id)
        iam_request = Request(IAMMeta.SYSTEM_ID, subject, action, resources, {})

        if not iam.is_allowed(iam_request):
            raise AuthFailedException(IAMMeta.SYSTEM_ID, subject, action, resources)
