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

from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import ValidationError

from gcloud.contrib.admin.permission import IsAdminPermission
from gcloud.contrib.admin.viewsets.mixins import TenantScopedAdminQuerysetMixin
from gcloud.core.apis.drf.viewsets import TaskTemplateViewSet
from gcloud.taskflow3.models import TaskTemplate


class AdminTaskTemplateViewSet(TenantScopedAdminQuerysetMixin, TaskTemplateViewSet):
    queryset = TaskTemplate.objects.filter(pipeline_template__isnull=False)
    permission_classes = [IsAdminPermission]
    admin_tenant_lookup = "project__tenant_id"

    @staticmethod
    def create_project_not_found(project_id):
        # 管理端原来由序列化器返回项目字段错误。
        return ValidationError({"project": [_("project不存在")]})

    def check_permissions(self, request):
        super().check_permissions(request)
        if self.action == "create":
            # 管理端使用 ADMIN_EDIT_ACTION，复用普通创建的项目归属校验。
            self.authorized_project = self.get_create_project(request)
