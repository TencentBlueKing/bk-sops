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

from rest_framework import permissions

from gcloud.common_template.models import CommonTemplate
from gcloud.conf import settings
from gcloud.constants import COMMON, PROJECT
from gcloud.contrib.template_market.models import TemplateSharedRecord
from gcloud.contrib.template_market.serializers import TemplateProjectBaseSerializer
from gcloud.iam_auth import IAMMeta, PermissionCheck, PermissionService, res_factory
from gcloud.iam_auth.exceptions import MultiAuthFailedException
from gcloud.iam_auth.utils import iam_multi_resource_auth_or_raise


class TemplatePreviewPermission(permissions.BasePermission):
    def has_permission(self, request, view):
        if not settings.ENABLE_TEMPLATE_MARKET:
            return False
        serializer = TemplateProjectBaseSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        params = serializer.validated_data
        template_id = params["template_id"]
        project_id = params["project_id"]
        if params["template_source"] == PROJECT:
            if not TemplateSharedRecord.objects.filter(project_id=project_id, template_id=template_id).exists():
                return False
            view.preview_template = view.queryset.filter(id=template_id, project_id=project_id).first()
            return view.preview_template is not None

        if params["template_source"] != COMMON:
            return False
        tenant_id = request.user.tenant_id
        template = (
            CommonTemplate.objects.visible_to(tenant_id)
            .select_related("pipeline_template")
            .filter(pk=template_id, pipeline_template__isnull=False)
            .first()
        )
        if not template:
            return False
        resource = res_factory.resources_for_common_flow_obj(template, tenant_id)[0]
        if not PermissionService().is_allowed(
            request.user.username, tenant_id, PermissionCheck(IAMMeta.COMMON_FLOW_VIEW_ACTION, resource)
        ):
            return False
        view.preview_template = template
        return True


class SharedTemplateRecordPermission(permissions.BasePermission):
    def has_permission(self, request, view):
        if not settings.ENABLE_TEMPLATE_MARKET:
            return False

        if view.action in ["create", "partial_update"]:
            username = request.user.username
            tenant_id = request.user.tenant_id
            serializer = view.serializer_class(data=request.data)
            serializer.is_valid(raise_exception=True)

            template_id_list = serializer.validated_data["templates"]
            try:
                iam_multi_resource_auth_or_raise(
                    username, IAMMeta.FLOW_EDIT_ACTION, template_id_list, "resources_list_for_flows", tenant_id
                )
            except MultiAuthFailedException:
                logging.exception("Template permission verification failed")
                return False

        return True
