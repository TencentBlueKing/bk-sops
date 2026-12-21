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

from django.db import IntegrityError
from django.test import TestCase
from pipeline.models import PipelineTemplate

from gcloud import err_code
from gcloud.common_template.apis.django import api as common_api
from gcloud.common_template.models import CommonTemplate
from gcloud.core.models import Project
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

    def _common_export(self, template):
        data = CommonTemplate.objects.export_templates([template.pk], tenant_id=template.tenant_id)
        return json.loads(json.dumps(data))

    def test_common_import_rejects_foreign_id_even_when_deleted(self):
        data = self._common_export(self.common_tmpl_b)
        self.common_tmpl_b.is_deleted = True
        self.common_tmpl_b.save(update_fields=["is_deleted"])
        with patch("gcloud.common_template.models.get_current_tenant_id", return_value="tenant-a"):
            result = CommonTemplate.objects.import_templates(data, True, "alice")
        self.assertFalse(result["result"])
        self.common_tmpl_b.refresh_from_db()
        self.assertTrue(self.common_tmpl_b.is_deleted)
        self.assertEqual(self.common_tmpl_b.tenant_id, "tenant-b")

    def test_common_import_rejects_foreign_pipeline_before_any_write(self):
        data = self._common_export(self.common_tmpl_a)
        foreign = self._common_export(self.common_tmpl_b)
        data["pipeline_template_data"]["template"].update(foreign["pipeline_template_data"]["template"])
        with patch("gcloud.template_base.models.PipelineTemplateWebWrapper.import_templates") as write:
            result = CommonTemplate.objects.import_templates(data, True, "alice", tenant_id="tenant-a")
        self.assertFalse(result["result"])
        write.assert_not_called()

    def test_common_import_overrides_own_template_and_rolls_back_on_failure(self):
        data = self._common_export(self.common_tmpl_a)
        pipeline_id = self.common_tmpl_a.pipeline_template_id
        data["pipeline_template_data"]["template"][pipeline_id]["name"] = "updated"
        with patch.object(CommonTemplate.objects, "update_or_create", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                CommonTemplate.objects.import_templates(data, True, "alice", tenant_id="tenant-a")
        self.common_tmpl_a.refresh_from_db()
        self.assertEqual(self.common_tmpl_a.pipeline_template.name, "common_a")
        result = CommonTemplate.objects.import_templates(data, True, "alice", tenant_id="tenant-a")
        self.assertTrue(result["result"])
        self.common_tmpl_a.refresh_from_db()
        self.assertEqual(self.common_tmpl_a.pipeline_template.name, "updated")
        self.assertEqual(self.common_tmpl_a.tenant_id, "tenant-a")

    def test_common_import_creates_new_template_in_target_tenant(self):
        data = self._common_export(self.common_tmpl_b)
        result = CommonTemplate.objects.import_templates(data, False, "alice", tenant_id="tenant-a")
        self.assertTrue(result["result"])
        created = CommonTemplate.objects.get(pk=next(iter(result["data"]["flows"])))
        self.assertEqual(created.tenant_id, "tenant-a")
        self.assertNotEqual(created.pipeline_template_id, self.common_tmpl_b.pipeline_template_id)

    def test_common_override_creates_missing_id_in_target_tenant(self):
        data = self._common_export(self.common_tmpl_b)
        pk = self.common_tmpl_b.pk
        pipeline = self.common_tmpl_b.pipeline_template
        self.common_tmpl_b.delete(real_delete=True)
        pipeline.delete()
        result = CommonTemplate.objects.import_templates(data, True, "alice", tenant_id="tenant-a")
        self.assertTrue(result["result"])
        self.assertEqual(CommonTemplate.objects.get(pk=pk).tenant_id, "tenant-a")

    def test_common_override_rechecks_pipeline_ownership_at_write_time(self):
        data = self._common_export(self.common_tmpl_b)
        pipeline_id = self.common_tmpl_b.pipeline_template_id
        data["pipeline_template_data"]["template"][pipeline_id]["name"] = "changed"
        template = data["template"].pop(str(self.common_tmpl_b.pk))
        template["id"] = self.common_tmpl_b.pk + 100
        data["template"][str(template["id"])] = template
        # Simulate a stale preflight: the ID was free at check time but now belongs to another tenant.
        check = {"can_override": True, "new_template": [], "override_template": []}
        with patch.object(CommonTemplate.objects, "import_operation_check", return_value=check):
            with self.assertRaises(IntegrityError):
                CommonTemplate.objects.import_templates(data, True, "alice", tenant_id="tenant-a")
        self.common_tmpl_b.refresh_from_db()
        self.assertEqual(self.common_tmpl_b.pipeline_template.name, "common_b")
        self.assertEqual(self.common_tmpl_b.tenant_id, "tenant-b")
