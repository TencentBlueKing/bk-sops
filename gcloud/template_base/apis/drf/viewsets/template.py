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

from django.conf import settings
from django.db.models import Q
from drf_yasg.utils import swagger_auto_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException
from rest_framework.response import Response

from gcloud.common_template.models import CommonTemplate
from gcloud.constants import TENANT_MODE_GLOBAL
from gcloud.contrib.audit.operations import audit_deleted_templates
from gcloud.core.apis.drf.viewsets import ApiMixin
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.template_base.apis.drf.permission import CommonTemplatePermission, ProjectTemplatePermission
from gcloud.template_base.apis.drf.serilaziers.template import BatchDeleteSerialzer, TemplateIdsSerializer
from gcloud.template_base.domains.template_manager import TemplateManager
from gcloud.utils.webhook import clear_scope_webhooks

logger = logging.getLogger("root")


class TemplateViewSet(ApiMixin, viewsets.GenericViewSet):
    template_ids_serializer = TemplateIdsSerializer

    @swagger_auto_schema(method="post", request_body=TemplateIdsSerializer, responses={200: BatchDeleteSerialzer})
    @action(methods=["post"], detail=False)
    def batch_delete(self, request, *args, **kwargs):
        """批量删除流程"""
        template_ids = request._authorized_batch_delete_template_ids
        instances_by_id = (
            {instance.id: instance for instance in self.tmpl_model.objects.filter(id__in=template_ids)}
            if settings.ENABLE_BK_AUDIT
            else {}
        )
        clear_result = clear_scope_webhooks(template_ids)
        if not clear_result["result"]:
            raise APIException(f'[batch_delete] clear_webhooks False: {clear_result["message"]}')

        manager = TemplateManager(template_model_cls=self.tmpl_model)
        result = manager.batch_delete(template_ids, request.user.tenant_id)
        if not result["result"]:
            raise APIException(f'[batch_delete] result False: {result["message"]}')
        audit_deleted_templates(
            request.user.username,
            self.tmpl_model,
            instances_by_id,
            result["data"].get("success", []),
        )
        return Response(result["data"])


class ProjectTemplateViewSet(TemplateViewSet):
    queryset = TaskTemplate.objects.all()
    permission_classes = [ProjectTemplatePermission]
    template_type = "project"
    tmpl_model = TaskTemplate


class CommonTemplateViewSet(TemplateViewSet):
    queryset = CommonTemplate.objects.filter(pipeline_template__isnull=False, is_deleted=False)
    permission_classes = [CommonTemplatePermission]
    template_type = "common"
    tmpl_model = CommonTemplate

    def get_queryset(self):
        """
        IAM V4 的多租户过滤逻辑
        支持全租户模式（tenant_mode='global'）和单租户模式（tenant_mode='single'）
        """
        queryset = super().get_queryset()
        tenant_id = self.request.user.tenant_id
        # 支持全租户流程：返回 global 流程 + 本租户的流程
        queryset = queryset.filter(Q(tenant_mode=TENANT_MODE_GLOBAL) | Q(tenant_id=tenant_id))
        return queryset
