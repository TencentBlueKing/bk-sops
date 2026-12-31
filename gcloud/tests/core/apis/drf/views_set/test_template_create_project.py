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
from unittest.mock import patch
from uuid import uuid4

import factory
from django.db.models import QuerySet, signals
from django.test import TestCase, override_settings
from django.urls import path
from pipeline.models import PipelineTemplate, Snapshot
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from gcloud.common_template.models import CommonTemplate
from gcloud.contrib.admin.viewsets.admin_task_template import AdminTaskTemplateViewSet
from gcloud.core.apis.drf.viewsets.task_template import TaskTemplateViewSet
from gcloud.core.models import Project
from gcloud.iam_auth import IAMMeta
from gcloud.iam_auth.exceptions import IAMV4Unavailable
from gcloud.label.models import TemplateLabelRelation
from gcloud.tasktmpl3.models import TaskTemplate

VIEW = "gcloud.core.apis.drf.viewsets.task_template"


urlpatterns = [
    path("api/v3/template/", TaskTemplateViewSet.as_view({"post": "create"})),
    path("admin/api/v3/template/", AdminTaskTemplateViewSet.as_view({"post": "create"})),
]


@override_settings(ROOT_URLCONF=__name__, MIDDLEWARE=["gcloud.iam_auth.middleware.IAMPermissionDeniedMiddleware"])
class TemplateCreateProjectTest(TestCase):
    client_class = APIClient

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # 默认以 V4 启动时也需要注册 V3 的创建者授权信号。
        from gcloud.iam_auth.resource_creator_action import flow  # noqa: F401

    @factory.django.mute_signals(signals.pre_save, signals.post_save)
    def setUp(self):
        self.user = SimpleNamespace(username="tester", tenant_id="default", is_authenticated=True)
        self.project = Project.objects.create(name="test-project", creator="tester", tenant_id="default")
        self.data = {
            "project": self.project.pk,
            "category": "Default",
            "name": "test-template",
            "pipeline_tree": json.dumps(
                {
                    "activities": {},
                    "gateways": {},
                    "flows": {},
                    "start_event": {"id": "s"},
                    "end_event": {"id": "e"},
                    "constants": {},
                    "outputs": [],
                }
            ),
            "notify_type": {"success": [], "fail": []},
            "default_flow_type": "common",
            "template_labels": [],
        }
        self.client.force_authenticate(user=self.user)
        self.iam = self.enterContext(patch("gcloud.iam_auth.service.PermissionService.is_allowed", return_value=True))
        self.pipeline = self.enterContext(patch(VIEW + ".manager.create_pipeline"))
        self.pipeline.side_effect = self.create_pipeline
        self.saved = self.enterContext(patch(VIEW + ".post_template_save_commit.send"))
        self.record = self.enterContext(patch(VIEW + ".operate_record_signal.send"))
        self.audit = self.enterContext(patch(VIEW + ".bk_audit_add_event"))
        self.enterContext(patch.object(TaskTemplateViewSet, "injection_auth_actions", return_value={}))
        self.client_for = self.enterContext(patch("gcloud.iam_auth.v3.client_for"))
        self.grant = self.client_for.return_value.grant_resource_creator_actions
        self.grant.return_value = (True, {})

    @staticmethod
    @factory.django.mute_signals(signals.pre_save, signals.post_save)
    def create_pipeline(name, creator, pipeline_tree, description):
        snapshot = Snapshot.objects.create_snapshot(pipeline_tree)
        template = PipelineTemplate.objects.create(
            template_id=uuid4().hex, name=name, creator=creator, snapshot=snapshot
        )
        return {"result": True, "data": template}

    def post(self, query="", view=TaskTemplateViewSet, request_format="json"):
        url = "/admin/api/v3/template/" if view is AdminTaskTemplateViewSet else "/api/v3/template/"
        return self.client.post(url + query, self.data, format=request_format, HTTP_X_REQUEST_ID="test-create")

    def assert_project_not_found(self, response):
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(),
            {
                "result": False,
                "code": "RESOURCE_NOT_FOUND",
                "message": "resource not found",
                "request_id": "test-create",
            },
        )

    def test_missing_project_preserves_resource_not_found(self):
        self.data["project"] = self.project.pk + 100
        self.assert_project_not_found(self.post())
        self.iam.assert_not_called()
        self.assert_no_create()

    def test_create_without_labels(self):
        del self.data["template_labels"]
        response = self.post()
        self.assertEqual(response.status_code, 201, response.data)
        template = TaskTemplate.objects.get(project=self.project)
        self.assertFalse(TemplateLabelRelation.objects.filter(template_id=template.pk).exists())

    def assert_no_create(self):
        self.pipeline.assert_not_called()
        self.assertFalse(TaskTemplate.objects.filter(project=self.project).exists())
        self.saved.assert_not_called()
        self.record.assert_not_called()
        self.audit.assert_not_called()
        self.grant.assert_not_called()

    @override_settings(IAM_VERSION="v3")
    def test_same_project_for_iam_save_and_creator_grant(self):
        self.data["project"] = str(self.project.pk)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.post("?project=" + str(self.project.pk))
            self.assertEqual(response.status_code, 201, response.data)
            self.grant.assert_not_called()
        self.iam.assert_called_once()
        self.assertEqual(self.iam.call_args.args[2].action_id, IAMMeta.FLOW_CREATE_ACTION)
        resource = self.iam.call_args.args[2].resource
        self.assertEqual(resource.id, str(self.project.pk))
        template = TaskTemplate.objects.get(project=self.project)
        self.assertEqual(template.creator, self.user.username)
        self.assertEqual(self.saved.call_args.kwargs["project_id"], self.project.pk)
        self.assertEqual(self.record.call_args.kwargs["project_id"], self.project.pk)
        self.assertIs(
            self.audit.call_args.kwargs["instance"].project, response.renderer_context["view"].authorized_project
        )
        self.client_for.assert_called_once_with(self.user.tenant_id)
        self.grant.assert_called_once()
        payload = self.grant.call_args.args[0]
        self.assertEqual(payload["id"], template.pk)
        self.assertEqual(payload["creator"], self.user.username)
        self.assertEqual(payload["ancestors"][0]["id"], self.project.pk)

    @override_settings(IAM_VERSION="v4")
    def test_body_only_and_admin_keep_their_own_actions(self):
        for view, action in [
            (TaskTemplateViewSet, IAMMeta.FLOW_CREATE_ACTION),
            (AdminTaskTemplateViewSet, IAMMeta.ADMIN_EDIT_ACTION),
        ]:
            with self.subTest(view=view), self.captureOnCommitCallbacks(execute=True):
                self.iam.reset_mock()
                response = self.post(view=view)
                self.assertEqual(response.status_code, 201, response.data)
                self.iam.assert_called_once()
                self.assertEqual(self.iam.call_args.args[2].action_id, action)
                self.assertEqual(self.audit.call_args.kwargs["instance"].project_id, self.project.pk)
                self.grant.assert_not_called()

    def test_integer_formats_use_the_same_iam_and_saved_project(self):
        pk = self.project.pk
        for value in (f" {pk} ", f"+{pk}", f"{pk:012d}", f"{pk}.0", float(pk)):
            with self.subTest(value=value):
                self.iam.reset_mock()
                self.data["project"] = value
                response = self.post(f"?project={pk}.00")
                self.assertEqual(response.status_code, 201, response.data)
                self.iam.assert_called_once()
                self.assertEqual(self.iam.call_args.args[2].resource.id, str(pk))
                self.assertEqual(self.audit.call_args.kwargs["instance"].project_id, pk)

    def test_multipart_project_values(self):
        pk = self.project.pk
        self.data.update(project=[str(pk), str(pk)], notify_type="{}", template_labels=["1"])
        self.assertEqual(self.post(request_format="multipart").status_code, 400)
        self.iam.assert_not_called()
        self.data["project"] = f" {pk} "
        response = self.post(request_format="multipart")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self.audit.call_args.kwargs["instance"].project_id, pk)

    def test_project_recheck_does_not_request_a_row_lock(self):
        # SQLite 不生成 FOR UPDATE，直接检查 ORM 的加锁标记。
        exists = QuerySet.exists
        project_checks = []

        def record_exists(queryset):
            if queryset.model is Project:
                project_checks.append(queryset.query.select_for_update)
            return exists(queryset)

        with patch.object(QuerySet, "exists", record_exists):
            response = self.post()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(project_checks, [False])

    def test_subprocess_scope_uses_authorized_project(self):
        with patch.object(
            CommonTemplate.objects, "validate_subprocess_scope", wraps=CommonTemplate.objects.validate_subprocess_scope
        ) as validate:
            response = self.post()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIs(validate.call_args.kwargs["project"], response.renderer_context["view"].authorized_project)

    def test_project_tenant_changed_after_iam(self):
        self.iam.side_effect = lambda *args, **kwargs: Project.objects.filter(pk=self.project.pk).update(
            tenant_id="other"
        )
        self.assert_project_not_found(self.post())
        self.assert_no_create()

    def test_invalid_project_rejected_before_iam(self):
        for value in (None, "", True, 1.5, "1.5", 0, -1, 2147483648, 10**50, [], {}):
            with self.subTest(value=value):
                self.data["project"] = value
                self.assertEqual(self.post().status_code, 400)
        self.data["project"] = self.project.pk
        self.assertEqual(self.post("?project=0").status_code, 400)
        self.assertEqual(self.post("?project=%s" % (self.project.pk + 1)).status_code, 400)
        self.assertEqual(self.post("?project={0}&project={0}".format(self.project.pk)).status_code, 400)
        del self.data["project"]
        self.assertEqual(self.post("?project=%s" % self.project.pk).status_code, 400)
        self.iam.assert_not_called()
        self.assert_no_create()

    def test_project_scope(self):
        self.user.tenant_id = ""
        self.assertEqual(self.post().status_code, 403)
        self.user.tenant_id = "other"
        other = self.post()
        self.user.tenant_id = "default"
        Project.objects.filter(pk=self.project.pk).update(is_disable=True)
        disabled = self.post()
        self.assert_project_not_found(other)
        self.assert_project_not_found(disabled)
        self.iam.assert_not_called()
        self.assert_no_create()

    def test_iam_denied_preserves_permission_application(self):
        self.iam.return_value = False
        for version in ("v3", "v4"):
            with self.subTest(version=version), override_settings(IAM_VERSION=version):
                response = self.post()
                self.assertEqual(response.status_code, 499)
                body = response.json()
                self.assertFalse(body["result"])
                self.assertEqual(body["code"], 499)
                self.assertEqual(body["request_id"], "test-create")
                (action,) = body["permission"]["actions"]
                self.assertEqual(action["id"], IAMMeta.FLOW_CREATE_ACTION)
                (related,) = action["related_resource_types"]
                self.assertEqual(related["type"], IAMMeta.PROJECT_RESOURCE)
                self.assertEqual(related["instances"][0][-1]["id"], str(self.project.pk))
        self.assert_no_create()

    def test_admin_iam_denied(self):
        self.iam.return_value = False
        response = self.post(view=AdminTaskTemplateViewSet)
        self.assertEqual(response.status_code, 499)
        self.assertEqual(response.json()["permission"]["actions"][0]["id"], IAMMeta.ADMIN_EDIT_ACTION)
        self.assert_no_create()

    def test_admin_project_unavailable_before_and_after_iam(self):
        def disable_before_save(view, request, *args, **kwargs):
            Project.objects.filter(pk=view.authorized_project.pk).update(is_disable=True)
            return TaskTemplateViewSet.create(view, request, *args, **kwargs)

        with patch.object(AdminTaskTemplateViewSet, "create", disable_before_save):
            after = self.post(view=AdminTaskTemplateViewSet)
        before = self.post(view=AdminTaskTemplateViewSet)
        self.assertEqual(before.status_code, 400)
        self.assertEqual(after.status_code, 400)
        self.assertEqual(before.json(), after.json())
        self.assertIn("project", before.json()["data"])
        self.assert_no_create()

    def test_project_disabled_after_iam(self):
        self.iam.side_effect = lambda *args, **kwargs: Project.objects.filter(pk=self.project.pk).update(
            is_disable=True
        )
        self.assert_project_not_found(self.post())
        self.assert_no_create()

    @override_settings(IAM_VERSION="v4")
    def test_iam_error_stops_creation(self):
        self.iam.side_effect = IAMV4Unavailable("IAM unavailable")
        response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "IAM_V4_UNAVAILABLE")
        self.assert_no_create()

    def test_missing_authorized_project_stops_creation(self):
        with self.assertRaises(PermissionDenied):
            TaskTemplateViewSet().create(SimpleNamespace(data=self.data, user=self.user))
        self.assert_no_create()

    @override_settings(IAM_VERSION="v3")
    def test_unexpected_saved_project_rolls_back_before_grant(self):
        def inconsistent_save(serializer):
            serializer.save()
            serializer.instance.project_id += 1

        with patch.object(TaskTemplateViewSet, "perform_create", side_effect=inconsistent_save):
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.post().status_code, 403)
        self.pipeline.assert_called_once()
        self.assertFalse(PipelineTemplate.objects.filter(name="test-template").exists())
        self.assertFalse(TaskTemplate.objects.filter(project=self.project).exists())
        self.grant.assert_not_called()
        self.saved.assert_not_called()
        self.record.assert_not_called()
        self.audit.assert_not_called()

    def test_reject_changed_project_after_permission_check(self):
        def change_data(request, **kwargs):
            request.data["project"] = self.project.pk + 1

        with patch("gcloud.core.apis.drf.viewsets.utils.IAMMixin.iam_auth_check", side_effect=change_data):
            self.assertEqual(self.post().status_code, 403)
        self.assert_no_create()

    def test_admin_project_is_tenant_scoped(self):
        self.user.tenant_id = "other"
        self.assertEqual(self.post(view=AdminTaskTemplateViewSet).status_code, 400)
        self.iam.assert_called_once()
        self.assertEqual(self.iam.call_args.args[2].action_id, IAMMeta.ADMIN_EDIT_ACTION)
        self.assert_no_create()
