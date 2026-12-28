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


class TenantScopedAdminQuerysetMixin:
    """按当前租户过滤非超级管理员的管理端查询范围。"""

    admin_tenant_lookup = "project__tenant_id"
    project_multi_tenant_filter = False
    model_multi_tenant_filter = False
    project_id_multi_tenant_filter = False
    taskflow_multi_tenant_filter = False

    def get_queryset(self):
        queryset = super().get_queryset()
        user = getattr(self.request, "user", None)
        if getattr(user, "is_superuser", False):
            return queryset
        tenant_id = getattr(user, "tenant_id", "")
        if not tenant_id:
            return queryset.none()
        return queryset.filter(**{self.admin_tenant_lookup: tenant_id})
