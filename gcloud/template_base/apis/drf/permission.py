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
from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied

from gcloud.common_template.models import CommonTemplate
from gcloud.iam_auth import IAMMeta, PermissionService, get_iam_client, res_factory
from gcloud.iam_auth.creator import is_flow_creator
from gcloud.iam_auth.models import Action, Subject
from gcloud.iam_auth.shortcuts import allow_or_raise_auth_failed
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.template_base.apis.drf.serilaziers.template_scheme import ParamsSerializer
from gcloud.template_base.domains.template_manager import TemplateManager
from gcloud.template_base.models import DefaultTemplateScheme


class TemplatePermissionMixin:
    """
    两种Template统一的鉴权逻辑，需要通过template_type区分
    """

    iam_mapping_config = {
        "project": {
            "delete_action": Action(IAMMeta.FLOW_DELETE_ACTION),
            "model": TaskTemplate,
            "resource_func": res_factory.resources_for_flow_obj,
        },
        "common": {
            "delete_action": Action(IAMMeta.COMMON_FLOW_DELETE_ACTION),
            "model": CommonTemplate,
            "resource_func": res_factory.resources_for_common_flow_obj,
        },
    }

    def has_permission(self, request, view):
        if view.action == "batch_delete":
            self.check_batch_delete_permission(request, view)
        return True

    def check_batch_delete_permission(self, request, view):
        serializer = view.template_ids_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        template_ids = serializer.validated_data["template_ids"]
        tenant_id = request.user.tenant_id
        config = self.iam_mapping_config[self.template_type]

        templates = list(TemplateManager(config["model"]).templates_for_batch_delete(template_ids, tenant_id))
        if len(templates) != len(template_ids):
            # Do not expose whether an ID belongs to another tenant or does not exist.
            raise PermissionDenied("template does not exist in current tenant")
        resources = [config["resource_func"](template, tenant_id)[0] for template in templates]
        PermissionService().require_resources(
            request.user.username,
            tenant_id,
            config["delete_action"].id,
            resources,
        )
        request._authorized_batch_delete_template_ids = template_ids


class ProjectTemplatePermission(TemplatePermissionMixin, permissions.BasePermission):
    template_type = "project"


class CommonTemplatePermission(TemplatePermissionMixin, permissions.BasePermission):
    template_type = "common"


class SchemeEditPermission(permissions.BasePermission):
    def has_permission(self, request, view):
        if view.detail:
            return True
        action = "edit" if view.action in ("create", "batch_operate") else "view"
        self.scheme_allow_or_raise_auth_failed(request, action=action)
        return True

    def has_object_permission(self, request, view, obj):
        action = "edit" if view.action in ("update", "partial_update", "destroy") else "view"
        self.scheme_allow_or_raise_auth_failed(request, action=action, scheme=obj)
        return True

    @staticmethod
    def scheme_allow_or_raise_auth_failed(request, action="view", scheme=None):
        # 详情以已保存的关联为准。列表和创建必须明确指定项目或公共流程，不能靠数字 ID 猜测类型。
        tenant_id = request.user.tenant_id
        if isinstance(scheme, DefaultTemplateScheme):
            project_id = scheme.project_id
            common = project_id == -1
            lookup = {"pk": scheme.template_id}
        else:
            data = request.query_params or request.data
            common = data.get("template_type") == "common"
            if scheme is None:
                params = ParamsSerializer(data=data)
                params.is_valid(raise_exception=True)
                data = request.scheme_params = params.validated_data
            project_id = data.get("project_id")
            if project_id is not None and not common and not str(project_id).isdecimal():
                raise PermissionDenied("invalid project")
            if common and project_id not in (None, -1, "-1"):
                raise PermissionDenied("conflicting template type and project")
            if scheme is None:
                if not common and project_id is None:
                    raise PermissionDenied("missing project or common template type")
                lookup = {"pk": data.get("template_id")}
            else:
                lookup = {"pipeline_template__id": scheme.template_id}

        if common:
            scope = CommonTemplate.objects.writable_by if action == "edit" else CommonTemplate.objects.visible_to
            queryset = scope(tenant_id)
        else:
            queryset = TaskTemplate.objects.filter(project__tenant_id=tenant_id, is_deleted=False)
            if project_id is not None:
                lookup["project_id"] = project_id
        template = (
            queryset.select_related("pipeline_template").filter(pipeline_template__isnull=False, **lookup).first()
        )
        if not template:
            raise PermissionDenied("template does not exist in current tenant")

        if common:
            scheme_action = IAMMeta.COMMON_FLOW_VIEW_ACTION if action == "view" else IAMMeta.COMMON_FLOW_EDIT_ACTION
            resources = res_factory.resources_for_common_flow_obj(template, tenant_id)
        else:
            if is_flow_creator(request.user.username, tenant_id, template.pk, project_id=template.project_id):
                request.scheme_template = template
                return True
            scheme_action = IAMMeta.FLOW_VIEW_ACTION if action == "view" else IAMMeta.FLOW_EDIT_ACTION
            resources = res_factory.resources_for_flow_obj(template, tenant_id)
        allow_or_raise_auth_failed(
            iam=get_iam_client(tenant_id),
            system=IAMMeta.SYSTEM_ID,
            subject=Subject("user", request.user.username),
            action=Action(scheme_action),
            resources=resources,
        )
        request.scheme_template = template
        return True
