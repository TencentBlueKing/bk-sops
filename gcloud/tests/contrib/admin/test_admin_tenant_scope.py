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

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import RequestFactory, SimpleTestCase

from gcloud.contrib.admin.views.taskflow import get_admin_taskflow
from gcloud.contrib.admin.views.templates import restore_template
from gcloud.contrib.admin.viewsets.admin_periodic_task_history import PeriodicTaskHistoryViewSet
from gcloud.iam_auth.view_interceptors.admin import AdminEditViewInterceptor

TASKFLOW_VIEW_MODULE = "gcloud.contrib.admin.views.taskflow"
TEMPLATES_VIEW_MODULE = "gcloud.contrib.admin.views.templates"


class AdminTaskflowTenantScopeTestCase(SimpleTestCase):
    """SOPS-04：管理端按任务 ID 读取任务时，非超管只能读本租户任务。"""

    @staticmethod
    def _request(is_superuser, tenant_id="tenant-a"):
        return SimpleNamespace(user=SimpleNamespace(is_superuser=is_superuser, tenant_id=tenant_id))

    def test_non_superuser_is_scoped_by_tenant(self):
        with patch(f"{TASKFLOW_VIEW_MODULE}.TaskFlowInstance") as taskflow_model:
            get_admin_taskflow(self._request(is_superuser=False), 1)

        taskflow_model.objects.get.assert_called_once_with(id=1, project__tenant_id="tenant-a")

    def test_superuser_keeps_full_visibility(self):
        with patch(f"{TASKFLOW_VIEW_MODULE}.TaskFlowInstance") as taskflow_model:
            get_admin_taskflow(self._request(is_superuser=True), 1)

        taskflow_model.objects.get.assert_called_once_with(id=1)


class AdminRestoreTemplateTenantScopeTestCase(SimpleTestCase):
    """SOPS-04：非超管恢复流程时同样受租户约束，超管保留全量运维能力。"""

    @staticmethod
    def _request(is_superuser, tenant_id="tenant-a"):
        request = RequestFactory().post(
            "/admin/restore_template/", data=json.dumps({"template_id": 1}), content_type="application/json"
        )
        request.user = SimpleNamespace(is_superuser=is_superuser, tenant_id=tenant_id)
        return request

    def _restore(self, request):
        with patch.object(AdminEditViewInterceptor, "process", return_value=None), patch(
            f"{TEMPLATES_VIEW_MODULE}.TaskTemplate"
        ) as template_model:
            template_model.objects.filter.return_value.update.return_value = 1
            response = restore_template(request)

        return template_model, json.loads(response.content)

    def test_non_superuser_restore_is_scoped_by_tenant(self):
        template_model, body = self._restore(self._request(is_superuser=False))

        template_model.objects.filter.assert_called_once_with(
            id=1, is_deleted=True, project__tenant_id="tenant-a"
        )
        self.assertEqual(body["data"]["affect"], 1)

    def test_superuser_restore_is_not_scoped_by_tenant(self):
        template_model, _ = self._restore(self._request(is_superuser=True))

        template_model.objects.filter.assert_called_once_with(id=1, is_deleted=True)


class AdminPeriodicTaskHistoryTenantScopeTestCase(SimpleTestCase):
    """SOPS-04：非超管查询周期任务历史时按任务所属项目的租户过滤。"""

    def _get_queryset(self, user):
        view = PeriodicTaskHistoryViewSet()
        view.request = SimpleNamespace(user=user)
        fake_queryset = MagicMock()

        with patch.object(PeriodicTaskHistoryViewSet, "queryset", fake_queryset):
            result = view.get_queryset()

        return fake_queryset, result

    def test_non_superuser_queryset_is_scoped_by_tenant(self):
        fake_queryset, result = self._get_queryset(SimpleNamespace(is_superuser=False, tenant_id="tenant-a"))

        fake_queryset.filter.assert_called_once_with(task__project__tenant_id="tenant-a")
        self.assertEqual(result, fake_queryset.filter.return_value)

    def test_superuser_queryset_is_not_scoped_by_tenant(self):
        fake_queryset, result = self._get_queryset(SimpleNamespace(is_superuser=True, tenant_id="tenant-a"))

        fake_queryset.filter.assert_not_called()
        self.assertEqual(result, fake_queryset)
