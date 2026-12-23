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

import inspect
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, TestCase
from pipeline.models import PipelineInstance, PipelineTemplate

from gcloud.contrib.admin.views import command as command_views
from gcloud.contrib.admin.views import search as search_view
from gcloud.contrib.admin.views import taskflow as taskflow_views
from gcloud.contrib.admin.views import templates as template_views
from gcloud.contrib.admin.viewsets.admin_periodic_task import AdminPeriodicTaskViewSet
from gcloud.contrib.admin.viewsets.admin_periodic_task_history import PeriodicTaskHistoryViewSet
from gcloud.contrib.admin.viewsets.admin_task_template import AdminTaskTemplateViewSet
from gcloud.contrib.admin.viewsets.admin_taskflow import AdminTaskFlowInstanceViewSet
from gcloud.core.models import Project
from gcloud.taskflow3.models import TaskFlowInstance
from gcloud.tasktmpl3.models import TaskTemplate


def _dummy_pipeline_tree():
    return {
        "id": "p1",
        "start_event": {"id": "s1", "type": "EmptyStartEvent", "incoming": "", "outgoing": "f1"},
        "end_event": {"id": "e1", "type": "EmptyEndEvent", "incoming": "f1", "outgoing": ""},
        "activities": {},
        "flows": {"f1": {"id": "f1", "source": "s1", "target": "e1"}},
        "gateways": {},
        "constants": {},
        "outputs": [],
    }


def _user(username="alice", tenant_id="tenant-a", is_superuser=False):
    return SimpleNamespace(username=username, tenant_id=tenant_id, is_superuser=is_superuser, is_authenticated=True)


class AdminTenantScopeTestCase(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.project_a = Project.objects.create(
            name="proj_a", creator="alice", bk_biz_id=201, from_cmdb=True, tenant_id="tenant-a"
        )
        self.project_b = Project.objects.create(
            name="proj_b", creator="bob", bk_biz_id=202, from_cmdb=True, tenant_id="tenant-b"
        )

        pt_a = PipelineTemplate.objects.create_model(_dummy_pipeline_tree(), name="tmpl_a", creator="alice")
        pt_b = PipelineTemplate.objects.create_model(_dummy_pipeline_tree(), name="tmpl_b", creator="bob")
        self.tmpl_a = TaskTemplate.objects.create(project=self.project_a, pipeline_template=pt_a, is_deleted=True)
        self.tmpl_b = TaskTemplate.objects.create(project=self.project_b, pipeline_template=pt_b, is_deleted=True)

        pi_a, _ = PipelineInstance.objects.create_instance(pt_a, _dummy_pipeline_tree(), name="task_a", creator="alice")
        pi_b, _ = PipelineInstance.objects.create_instance(pt_b, _dummy_pipeline_tree(), name="task_b", creator="bob")
        self.task_a = TaskFlowInstance.objects.create(project=self.project_a, pipeline_instance=pi_a)
        self.task_b = TaskFlowInstance.objects.create(project=self.project_b, pipeline_instance=pi_b)

    def test_get_admin_taskflow_scopes_non_superuser_by_tenant(self):
        req_a = SimpleNamespace(user=_user(tenant_id="tenant-a", is_superuser=False))
        self.assertEqual(taskflow_views.get_admin_taskflow(req_a, self.task_a.id).id, self.task_a.id)
        with self.assertRaises(TaskFlowInstance.DoesNotExist):
            taskflow_views.get_admin_taskflow(req_a, self.task_b.id)

        req_super = SimpleNamespace(user=_user(tenant_id="tenant-a", is_superuser=True))
        self.assertEqual(taskflow_views.get_admin_taskflow(req_super, self.task_b.id).id, self.task_b.id)

    @patch("gcloud.iam_auth.view_interceptors.admin.AdminViewViewInterceptor.process")
    def test_get_node_v1_history_log_requires_task_and_node_for_non_superuser(self, _intercept):
        req = self.factory.get("/admin/taskflow/node/history/log/", {"node_id": "s1", "history_id": "1"})
        req.user = _user(tenant_id="tenant-a", is_superuser=False)
        resp = taskflow_views.get_node_v1_history_log(req)
        self.assertFalse(json.loads(resp.content)["result"])

        req_other = self.factory.get(
            "/admin/taskflow/node/history/log/",
            {"node_id": "s1", "history_id": "1", "task_id": str(self.task_b.id)},
        )
        req_other.user = _user(tenant_id="tenant-a", is_superuser=False)
        resp_other = taskflow_views.get_node_v1_history_log(req_other)
        self.assertFalse(json.loads(resp_other.content)["result"])

        req_bad_node = self.factory.get(
            "/admin/taskflow/node/history/log/",
            {"node_id": "missing_node", "history_id": "1", "task_id": str(self.task_a.id)},
        )
        req_bad_node.user = _user(tenant_id="tenant-a", is_superuser=False)
        resp_bad_node = taskflow_views.get_node_v1_history_log(req_bad_node)
        self.assertFalse(json.loads(resp_bad_node.content)["result"])

    @patch("gcloud.iam_auth.view_interceptors.admin.AdminEditViewInterceptor.process")
    def test_restore_template_scopes_non_superuser_and_notify_maintenance_requires_superuser(self, _intercept):
        req = self.factory.post(
            "/admin/template/restore/",
            data=json.dumps({"template_id": self.tmpl_b.id}),
            content_type="application/json",
        )
        req.user = _user(tenant_id="tenant-a", is_superuser=False)
        resp = template_views.restore_template(req)
        self.assertEqual(json.loads(resp.content)["data"]["affect"], 0)
        self.tmpl_b.refresh_from_db()
        self.assertTrue(self.tmpl_b.is_deleted)

        req_loadable = self.factory.get("/admin/template/make_template_notify_type_loadable/")
        req_loadable.user = _user(tenant_id="tenant-a", is_superuser=False)
        resp_loadable = template_views.make_template_notify_type_loadable(req_loadable)
        self.assertEqual(resp_loadable.status_code, 403)

    @patch("gcloud.iam_auth.view_interceptors.admin.AdminViewViewInterceptor.process")
    def test_search_scopes_by_tenant_for_non_superuser(self, _intercept):
        req_other_task = self.factory.post(
            "/admin/search/",
            data=json.dumps({"keyword": str(self.task_b.id)}),
            content_type="application/json",
        )
        req_other_task.user = _user(tenant_id="tenant-a", is_superuser=False)
        resp = search_view(req_other_task)
        self.assertEqual(json.loads(resp.content)["data"]["matched"], [])

        req_other_proj = self.factory.post(
            "/admin/search/",
            data=json.dumps({"keyword": "proj_b"}),
            content_type="application/json",
        )
        req_other_proj.user = _user(tenant_id="tenant-a", is_superuser=False)
        resp_proj = search_view(req_other_proj)
        self.assertEqual(json.loads(resp_proj.content)["data"]["matched"], [])

        req_super = self.factory.post(
            "/admin/search/",
            data=json.dumps({"keyword": "proj_b"}),
            content_type="application/json",
        )
        req_super.user = _user(tenant_id="tenant-a", is_superuser=True)
        resp_super = search_view(req_super)
        self.assertGreater(len(json.loads(resp_super.content)["data"]["matched"]), 0)

    def test_command_views_require_superuser(self):
        non_super = _user(tenant_id="tenant-a", is_superuser=False)
        for view_fn, args in (
            (command_views.delete_cache_key, ("k",)),
            (command_views.get_cache_key, ("k",)),
            (command_views.get_settings, ()),
            (command_views.migrate_pipeline_parent_data, ()),
            (command_views.get_enabled_periodic_task, ()),
        ):
            req = self.factory.get("/admin/cmd/")
            req.user = non_super
            self.assertEqual(view_fn(req, *args).status_code, 403)

    @patch("gcloud.contrib.admin.views.command.force_tasks")
    def test_batch_revoke_task_scopes_non_superuser_by_tenant(self, mock_force_tasks):
        req = SimpleNamespace(
            user=_user(tenant_id="tenant-a", is_superuser=False),
            data={"project_id": self.project_b.id, "task_ids": [self.task_b.id]},
        )
        # Wrapped view enforces superuser check
        resp_forbidden = command_views.batch_revoke_task.cls.post(None, req)
        self.assertEqual(resp_forbidden.status_code, 403)

        # Unwrapped view body still scopes query by project__tenant_id for non-superuser
        inner_view = inspect.unwrap(command_views.batch_revoke_task.cls.post.__closure__[0].cell_contents)
        resp = inner_view(req)
        self.assertTrue(json.loads(resp.content)["result"])
        mock_force_tasks.assert_not_called()

    def test_admin_viewsets_scope_queryset_by_tenant(self):
        for viewset_cls, expected_ids in (
            (AdminTaskFlowInstanceViewSet, [self.task_a.id]),
            (AdminTaskTemplateViewSet, [self.tmpl_a.id]),
        ):
            vs = viewset_cls()
            vs.action = "list"
            vs.request = SimpleNamespace(user=_user(tenant_id="tenant-a", is_superuser=False))
            self.assertEqual(list(vs.get_queryset().values_list("id", flat=True)), expected_ids)

            vs.request = SimpleNamespace(user=_user(tenant_id="", is_superuser=False))
            self.assertEqual(list(vs.get_queryset().values_list("id", flat=True)), [])

            vs.request = SimpleNamespace(user=_user(tenant_id="tenant-a", is_superuser=True))
            self.assertEqual(vs.get_queryset().count(), 2)

        for viewset_cls in (AdminPeriodicTaskViewSet, PeriodicTaskHistoryViewSet):
            vs = viewset_cls()
            vs.action = "list"
            vs.request = SimpleNamespace(user=_user(tenant_id="tenant-a", is_superuser=False))
            qs = vs.get_queryset()
            self.assertIsNotNone(qs)
            vs.request = SimpleNamespace(user=_user(tenant_id="", is_superuser=False))
            self.assertEqual(vs.get_queryset().count(), 0)
