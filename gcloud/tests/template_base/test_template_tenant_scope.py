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
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.test import TestCase
from pipeline.models import PipelineTemplate

from gcloud import err_code
from gcloud.common_template.apis.django import api as common_api
from gcloud.common_template.models import CommonTemplate
from gcloud.core.models import Project
from gcloud.iam_auth import IAMMeta, PermissionCheck, PermissionService, res_factory
from gcloud.iam_auth.repository import list_creator_local_ids
from gcloud.iam_auth.resource_api_v3 import Provider
from gcloud.iam_auth.resource_api_v4.providers import PROVIDERS
from gcloud.iam_auth.v3 import policy_queryset
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.template_base.apis.django import api as template_base_api
from gcloud.template_base.domains.importer import TemplateImporter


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


def _make_request(data, username="alice", tenant_id="tenant-a"):
    return SimpleNamespace(
        user=SimpleNamespace(username=username, tenant_id=tenant_id),
        data=data,
        method="POST",
        META={},
    )


class TemplateTenantScopeTestCase(TestCase):
    def setUp(self):
        self.project_a = Project.objects.create(
            name="proj_a", creator="alice", bk_biz_id=101, from_cmdb=True, tenant_id="tenant-a"
        )
        self.project_b = Project.objects.create(
            name="proj_b", creator="bob", bk_biz_id=102, from_cmdb=True, tenant_id="tenant-b"
        )
        pt_a = PipelineTemplate.objects.create_model(_dummy_pipeline_tree(), name="tmpl_a", creator="alice")
        pt_b = PipelineTemplate.objects.create_model(_dummy_pipeline_tree(), name="tmpl_b", creator="bob")
        pt_ca = PipelineTemplate.objects.create_model(_dummy_pipeline_tree(), name="common_a", creator="alice")
        pt_cb = PipelineTemplate.objects.create_model(_dummy_pipeline_tree(), name="common_b", creator="bob")

        self.task_tmpl_a = TaskTemplate.objects.create(project=self.project_a, pipeline_template=pt_a)
        self.task_tmpl_b = TaskTemplate.objects.create(project=self.project_b, pipeline_template=pt_b)
        self.common_tmpl_a = CommonTemplate.objects.create(pipeline_template=pt_ca, tenant_id="tenant-a")
        self.common_tmpl_b = CommonTemplate.objects.create(pipeline_template=pt_cb, tenant_id="tenant-b")

    def test_is_full_param_process_filters_by_tenant(self):
        captured = {}

        @template_base_api.is_full_param_process(CommonTemplate, project_related=False)
        def _common_view(request):
            captured["ids"] = request.data["template_id_list"]
            return {"ok": True}

        _common_view(_make_request({"is_full": True, "template_id_list": []}, tenant_id="tenant-a"))
        self.assertEqual(captured["ids"], [self.common_tmpl_a.id])

        @template_base_api.is_full_param_process(TaskTemplate, project_related=True)
        def _project_view(request, project_id):
            captured["proj_ids"] = request.data["template_id_list"]
            return {"ok": True}

        resp = _project_view(
            _make_request({"is_full": True, "template_id_list": []}, tenant_id="tenant-a"),
            project_id=self.project_b.id,
        )
        self.assertFalse(json.loads(resp.content)["result"])
        self.assertEqual(json.loads(resp.content)["code"], err_code.REQUEST_FORBIDDEN_INVALID.code)

        _project_view(
            _make_request({"is_full": True, "template_id_list": []}, tenant_id="tenant-a"),
            project_id=self.project_a.id,
        )
        self.assertEqual(captured["proj_ids"], [self.task_tmpl_a.id])

    @patch("gcloud.iam_auth.view_interceptors.base_template.YamlExportInterceptor.process")
    @patch("gcloud.template_base.apis.django.api.YamlSchemaConverterHandler")
    def test_export_yaml_templates_rejects_cross_tenant_project_and_ids(self, mock_converter_cls, _mock_intercept):
        mock_converter = MagicMock()
        mock_converter.convert.return_value = {"result": True, "data": []}
        mock_converter_cls.return_value = mock_converter

        raw_view = inspect.unwrap(template_base_api.export_yaml_templates.cls.post)

        # Cross-tenant project rejected
        resp = raw_view(
            None,
            _make_request(
                {
                    "template_id_list": [self.task_tmpl_b.id],
                    "template_type": "project",
                    "project_id": self.project_b.id,
                    "is_full": False,
                },
                tenant_id="tenant-a",
            ),
        )
        self.assertFalse(json.loads(resp.content)["result"])
        self.assertEqual(json.loads(resp.content)["code"], err_code.REQUEST_FORBIDDEN_INVALID.code)

        # Cross-tenant explicit common template ID rejected
        resp = raw_view(
            None,
            _make_request(
                {
                    "template_id_list": [self.common_tmpl_a.id, self.common_tmpl_b.id],
                    "template_type": "common",
                    "project_id": None,
                    "is_full": False,
                },
                tenant_id="tenant-a",
            ),
        )
        self.assertFalse(json.loads(resp.content)["result"])
        self.assertEqual(json.loads(resp.content)["code"], err_code.REQUEST_FORBIDDEN_INVALID.code)

    @patch("gcloud.iam_auth.view_interceptors.base_template.YamlImportInterceptor.process")
    @patch("gcloud.template_base.apis.django.api.TemplateImporter.import_template")
    @patch("gcloud.template_base.apis.django.api.YamlSchemaConverterHandler")
    def test_import_yaml_templates_validates_project_tenant_and_passes_tenant_id(
        self, mock_converter_cls, mock_import_template, _mock_intercept
    ):
        raw_view = inspect.unwrap(template_base_api.import_yaml_templates.cls.post)

        resp = raw_view(
            None,
            _make_request(
                {
                    "data_file": MagicMock(),
                    "template_type": "project",
                    "project_id": self.project_b.id,
                    "override_mappings": {},
                    "refer_mappings": {},
                    "template_kwargs": {},
                },
                tenant_id="tenant-a",
            ),
        )
        self.assertFalse(json.loads(resp.content)["result"])
        mock_import_template.assert_not_called()

        mock_converter = MagicMock()
        mock_converter.load_yaml_docs.return_value = {"result": True, "data": []}
        mock_converter.reconvert.return_value = {
            "result": True,
            "data": {"template_order": [], "templates": {}},
        }
        mock_converter_cls.return_value = mock_converter
        mock_import_template.return_value = {"result": True, "data": []}

        resp = raw_view(
            None,
            _make_request(
                {
                    "data_file": MagicMock(),
                    "template_type": "project",
                    "project_id": self.project_a.id,
                    "override_mappings": {},
                    "refer_mappings": {},
                    "template_kwargs": {},
                },
                tenant_id="tenant-a",
            ),
        )
        self.assertTrue(json.loads(resp.content)["result"])
        self.assertEqual(mock_import_template.call_args.kwargs["tenant_id"], "tenant-a")

    def test_template_importer_scopes_override_by_tenant(self):
        importer = TemplateImporter(TaskTemplate)
        result = importer.import_template(
            operator="alice",
            template_data=[
                {
                    "id": "tmp1",
                    "name": "overwrite_other_tenant",
                    "description": "",
                    "pipeline_tree": _dummy_pipeline_tree(),
                    "override_template_id": self.task_tmpl_b.id,
                    "refer_template_config": None,
                    "template_kwargs": {"project_id": self.project_a.id},
                }
            ],
            project_id=self.project_a.id,
            bk_biz_id=self.project_a.bk_biz_id,
            tenant_id="tenant-a",
        )
        self.assertFalse(result["data"][0]["result"])

        common_importer = TemplateImporter(CommonTemplate)
        common_result = common_importer.import_template(
            operator="alice",
            template_data=[
                {
                    "id": "tmp2",
                    "name": "overwrite_other_common",
                    "description": "",
                    "pipeline_tree": _dummy_pipeline_tree(),
                    "override_template_id": self.common_tmpl_b.id,
                    "refer_template_config": None,
                    "template_kwargs": {"tenant_id": "tenant-a"},
                }
            ],
            project_id=None,
            bk_biz_id=None,
            tenant_id="tenant-a",
        )
        self.assertFalse(common_result["data"][0]["result"])

    def test_common_template_import_operation_check_blocks_other_tenant_override(self):
        template_data = {
            "template": {
                str(self.common_tmpl_b.id): {
                    "id": self.common_tmpl_b.id,
                    "pipeline_template_str_id": "pid_b",
                }
            },
            "pipeline_template_data": {"template": {"pid_b": {"name": "common_b"}}},
        }
        check_info = CommonTemplate.objects.import_operation_check(template_data, tenant_id="tenant-a")
        self.assertFalse(check_info["can_override"])
        self.assertEqual(check_info["override_template"], [])

    @patch("gcloud.iam_auth.view_interceptors.common_template.BatchFormInterceptor.process")
    @patch("gcloud.common_template.apis.django.api.base_batch_form")
    def test_common_batch_form_passes_tenant_filter(self, mock_base_batch_form, _mock_intercept):
        mock_base_batch_form.return_value = {"result": True}
        req = _make_request({"templates": [{"id": self.common_tmpl_a.id, "version": "v1"}]}, tenant_id="tenant-a")
        raw_view = inspect.unwrap(common_api.batch_form.cls.post)
        raw_view(None, req)
        mock_base_batch_form.assert_called_once_with(req, CommonTemplate, {"tenant_id": "tenant-a"})


class CommonSharingTest(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="a", creator="alice", tenant_id="tenant-a", bk_biz_id=101, from_cmdb=True
        )
        self.other = Project.objects.create(
            name="b", creator="alice", tenant_id="tenant-b", bk_biz_id=202, from_cmdb=True
        )
        self.shared = self.make("shared", "system", "global")
        self.legacy = self.make("legacy", "", "global")
        self.private = self.make("private", "system", "single")
        self.local = self.make("local", "tenant-a", "single")

    @staticmethod
    def make(name, tenant_id, mode):
        pt = PipelineTemplate.objects.create_model(_dummy_pipeline_tree(), name=name, creator="alice")
        return CommonTemplate.objects.create(pipeline_template=pt, tenant_id=tenant_id, tenant_mode=mode)

    def test_same_name_is_not_a_shared_owner(self):
        for template in (self.legacy, self.shared):
            resource = res_factory.resources_for_common_flow(template.pk, "tenant-a")[0]
            self.assertFalse(resource.attribute["iam_resource_owner"])
            self.assertEqual(
                res_factory.resources_for_common_flow(template.pk, "system")[0].attribute["iam_resource_owner"], "alice"
            )
            client = MagicMock()
            client.direct_auth.return_value = False
            with self.settings(IAM_VERSION="v4"):
                allowed = PermissionService(client).is_allowed(
                    "alice", "tenant-a", PermissionCheck(IAMMeta.COMMON_FLOW_EDIT_ACTION, resource)
                )
                self.assertFalse(allowed)
        self.assertEqual(list_creator_local_ids("common_flow", "alice", "tenant-a"), {str(self.local.pk)})
        qs, fields = policy_queryset("common_flow", "tenant-a")
        self.assertEqual(list(qs.filter(**{fields["common_flow.iam_resource_owner"]: "alice"})), [self.local])

    def test_approvers_are_not_matched_by_name_across_tenants(self):
        provider = PROVIDERS["common_flow"]
        self.assertEqual(provider._approvers(self.shared, "tenant-a"), [])
        rows = Provider(provider).fetch_instance_info(SimpleNamespace(ids=[self.shared.pk]), bk_tenant_id="tenant-a")
        self.assertEqual(rows.results[0]["_bk_iam_approver_"], [])

    def test_active_backend_with_local_and_shared_templates(self):
        tenant = "tenant-a" if settings.ENABLE_MULTI_TENANT_MODE else "default"
        local = self.make("other", tenant, "single")
        client = MagicMock()
        service = PermissionService(client)
        for expected in [False, True]:
            client.return_value.is_allowed.return_value = expected
            client.direct_auth.return_value = expected
            for template in [local, self.shared]:
                resource = res_factory.resources_for_common_flow(template.pk, tenant)[0]
                result = service.is_allowed("alice", tenant, PermissionCheck(IAMMeta.COMMON_FLOW_VIEW_ACTION, resource))
                self.assertEqual(result, expected or (settings.IAM_VERSION == "v4" and template == local))
        self.assertEqual(res_factory.resources_for_common_flow(self.private.pk, tenant), [])
