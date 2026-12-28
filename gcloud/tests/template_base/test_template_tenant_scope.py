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
from copy import deepcopy
from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, patch

import yaml
from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.test import TestCase, override_settings
from django.utils import timezone
from iam.api.client import Client
from pipeline.exceptions import PipelineException
from pipeline.models import PipelineTemplate, TemplateRelationship, TemplateScheme
from rest_framework.exceptions import PermissionDenied, ValidationError

from gcloud import err_code
from gcloud.apigw.validators.create_periodic_task import CreatePriodicTaskValidator
from gcloud.apigw.validators.create_task import CreateTaskValidator, task_template_source
from gcloud.apigw.views.create_and_start_task import create_and_start_task
from gcloud.apigw.views.create_periodic_task import create_periodic_task
from gcloud.apigw.views.get_common_template_list import get_common_template_list
from gcloud.apigw.views.get_periodic_task_info import get_periodic_task_info
from gcloud.apigw.views.get_periodic_task_list import get_periodic_task_list
from gcloud.apigw.views.get_template_list import get_template_list
from gcloud.apigw.views.modify_template_notify import TemplateNotifyUpdateSerializer, modify_template_notify
from gcloud.apigw.views.task_node_selector import TaskNodeSelectionValidationError
from gcloud.apigw.views.utils import format_template_data, format_template_list_data
from gcloud.clocked_task.models import ClockedTask
from gcloud.clocked_task.tasks import parse_exclude_task_nodes_id_from_params
from gcloud.common_template.apis.django import api as common_api
from gcloud.common_template.models import CommonTemplate
from gcloud.contrib.template_market.viewsets import TemplatePreviewAPIView
from gcloud.core.apis.drf.serilaziers.common_template import (
    CommonTemplateListSerializer,
    CommonTemplateSerializer,
    CreateCommonTemplateSerializer,
)
from gcloud.core.apis.drf.serilaziers.taskflow_instance import CreateTaskFlowInstanceSerializer
from gcloud.core.apis.drf.viewsets.common_template import CommonTemplateViewSet as CommonFlowViewSet
from gcloud.core.apis.drf.viewsets.periodic_task import PeriodicTaskFilter, PeriodicTaskPermission
from gcloud.core.apis.drf.viewsets.taskflow import TaskFlowInstanceViewSet
from gcloud.core.models import Project
from gcloud.exceptions import FlowExportError
from gcloud.iam_auth import IAMMeta, PermissionCheck, PermissionService, res_factory
from gcloud.iam_auth.conf import COMMON_FLOW_ACTIONS
from gcloud.iam_auth.exceptions import IAMPermissionDenied, MultiAuthFailedException
from gcloud.iam_auth.repository import list_creator_local_ids
from gcloud.iam_auth.resource_api_v3 import Provider
from gcloud.iam_auth.resource_api_v4.providers import PROVIDERS
from gcloud.iam_auth.v3 import policy_queryset
from gcloud.iam_auth.view_interceptors.apigw.create_periodic_task import CreatePeriodicTaskInterceptor
from gcloud.iam_auth.view_interceptors.apigw.create_task import CreateTaskInterceptor
from gcloud.periodictask.api import get_period_tasks_with_expired_template
from gcloud.periodictask.models import PeriodicTask
from gcloud.shortcuts.message import send_periodic_task_message
from gcloud.taskflow3.apis.drf.viewsets.preview_task_tree import PreviewTaskTreeWithSchemesView
from gcloud.taskflow3.models import TaskFlowInstance, TaskFlowInstanceManager
from gcloud.tasktmpl3.apis.drf.permissions import BatchTemplateFormWithSchemesPermissions
from gcloud.tasktmpl3.apis.drf.viewsets.batch_form_with_schemes import BatchTemplateFormWithSchemesView
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.template_base.apis.django import api as template_base_api
from gcloud.template_base.apis.drf.permission import SchemeEditPermission
from gcloud.template_base.apis.drf.viewsets.template import CommonTemplateViewSet, ProjectTemplateViewSet
from gcloud.template_base.apis.drf.viewsets.template_scheme import DefaultTemplateSchemeViewSet, TemplateSchemeViewSet
from gcloud.template_base.domains.converter_handler import YamlSchemaConverterHandler
from gcloud.template_base.domains.importer import TemplateImporter
from gcloud.template_base.domains.template_manager import TemplateManager
from gcloud.template_base.models import DefaultTemplateScheme
from gcloud.tests.taskflow3.test_execution_scope_validation import _build_two_node_tree
from pipeline_web.preview import preview_template_tree_with_schemes
from pipeline_web.wrapper import PipelineTemplateWebWrapper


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

    def test_read_write_and_task_scopes(self):
        manager = CommonTemplate.objects
        request = _make_request(
            {
                "templates": [
                    {"id": item.pk, "version": item.version}
                    for item in (self.shared, self.legacy, self.private, self.local)
                ]
            }
        )
        data = json.loads(
            template_base_api.base_batch_form(request, CommonTemplate, {"tenant_id": "tenant-a"}).content
        )["data"]
        self.assertEqual(set(data), {str(item.pk) for item in (self.shared, self.legacy, self.local)})
        self.assertEqual(set(manager.writable_by("tenant-a")), {self.local})
        self.assertEqual(set(manager.writable_by("system")), {self.shared, self.legacy, self.private})
        self.assertFalse(manager.visible_to(None).exists())
        serializer = CreateTaskFlowInstanceSerializer(data={"template_source": "common"}, context={"request": request})
        for template in (self.shared, self.legacy, self.local):
            self.assertEqual(serializer.validate_template(template.pk), template)
            self.assertEqual(manager.usable_by(self.project, template.pk), template)
        with self.assertRaises(ValidationError):
            serializer.validate_template(self.private.pk)
        self.local.extra_info = {"project_scope": [str(self.other.pk)]}
        self.local.save()
        with self.assertRaises(CommonTemplate.DoesNotExist):
            manager.usable_by(self.project, self.local.pk)

    def test_global_parent_rejects_private_children(self):
        serializer = CreateCommonTemplateSerializer(context={"request": _make_request({}, tenant_id="system")})

        def validate(child):
            tree = _dummy_pipeline_tree()
            tree["activities"]["a"] = {"type": "SubProcess", "template_source": "common", "template_id": child.pk}
            return serializer.validate(
                {"tenant_mode": "global", "extra_info": {"project_scope": ["*"]}, "pipeline_tree": json.dumps(tree)}
            )

        for child in (self.local, self.private):
            with self.assertRaises(ValidationError):
                validate(child)
        self.assertEqual(validate(self.shared)["tenant_id"], "system")

    def test_legacy_import_checks_global_parent(self):
        def check(child, proxy="", receivers=None):
            data = {
                "template": {
                    str(item.pk): {"id": item.pk, "pipeline_template_str_id": item.name}
                    for item in (self.shared, child)
                },
                "pipeline_template_data": {
                    "template": {
                        "shared": {
                            "name": "shared",
                            "tree": {"activities": {"a": {"type": "SubProcess", "template_id": child.name}}},
                        },
                        child.name: {"name": child.name, "tree": {"activities": {"a": {"executor_proxy": proxy}}}},
                    }
                },
            }
            data["template"][str(self.shared.pk)]["notify_receivers"] = json.dumps(receivers or {})
            return CommonTemplate.objects.import_operation_check(data, tenant_id="system")["can_override"]

        self.assertFalse(check(self.private))
        self.assertTrue(check(self.legacy))
        self.assertFalse(check(self.legacy, "alice"))
        self.assertFalse(check(self.legacy, receivers={"extra_info": {"bkchat": {"fail": "group"}}}))

    def test_yaml_import_rejects_private_child_of_global_parent(self):
        tree = _dummy_pipeline_tree()
        tree["activities"]["child"] = {"type": "SubProcess", "template_id": self.private.pk}
        item = {
            "name": "parent",
            "description": "",
            "pipeline_tree": tree,
            "id": "tpl",
            "template_kwargs": {"tenant_mode": "global"},
            "override_template_id": None,
            "refer_template_config": None,
        }
        result = TemplateImporter(CommonTemplate).import_template("alice", [item], None, None, tenant_id="system")
        self.assertFalse(result["data"][0]["result"])
        self.assertIn("全租户", result["data"][0]["message"])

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

    @patch("gcloud.taskflow3.apis.drf.viewsets.preview_task_tree.TaskFlowInstance.objects.filter")
    def test_foreign_project_rejected_before_preview_or_history(self, history):
        request = _make_request(
            {
                "project_id": self.other.pk,
                "template_id": str(self.shared.pk),
                "version": "v1",
                "scheme_id_list": [],
                "template_source": "common",
            }
        )
        view = PreviewTaskTreeWithSchemesView()
        view.request, view.format_kwarg = request, None
        self.assertFalse(view.post(request).data["result"])
        history.assert_not_called()

    @patch("gcloud.taskflow3.apis.drf.viewsets.preview_task_tree.allow_or_raise_auth_failed")
    def test_common_editor_preview_keeps_iam_and_checks_scope_only_for_project_use(self, authorize):
        target = Project.objects.create(name="target", tenant_id="tenant-a", creator="alice", bk_biz_id=103)
        self.local.extra_info = {"project_scope": [str(target.pk)]}
        self.local.save()
        for project, expected in [(None, True), (self.project, False), (target, True)]:
            data = {"template_id": str(self.local.pk), "template_source": "common", "version": "", "scheme_id_list": []}
            if project:
                data["project_id"] = project.pk
            request = _make_request(data)
            view = PreviewTaskTreeWithSchemesView()
            view.request, view.format_kwarg = request, None
            self.assertEqual(view.post(request).data["result"], expected)
            self.assertEqual(authorize.call_args.args[3].id, IAMMeta.COMMON_FLOW_VIEW_ACTION)
            self.assertEqual(authorize.call_args.args[4][0].id, str(self.local.pk))
        self.assertEqual(authorize.call_count, 3)

    def test_execution_binds_after_server_rebuild(self):
        request = _make_request({})
        serializer = CreateTaskFlowInstanceSerializer(context={"request": request})
        for template, expected in [(self.shared, 101), (self.legacy, 101), (self.local, 11)]:
            fixed = {"value": 11, "hook": False}
            linked = {"value": "${biz}", "hook": True}
            nested = {
                "activities": {
                    "x": {"type": "ServiceActivity", "component": {"data": {"bk_biz_id": fixed, "biz_cc_id": linked}}}
                }
            }
            tree = {
                "activities": {"a": {"type": "SubProcess", "pipeline": nested}},
                "constants": {"biz": {"source_tag": "job.bk_biz_id", "value": 11}},
            }
            with patch.object(serializer, "_build_pipeline_tree_from_template", return_value=tree):
                attrs = serializer.validate(
                    {"template": template, "project": self.project, "template_source": "common"}
                )
            self.assertEqual(fixed["value"], expected)
            self.assertEqual(linked["value"], "${biz}")
            self.assertEqual(attrs["pipeline_tree"]["constants"]["biz"]["value"], expected)

    @patch("gcloud.template_base.apis.drf.permission.allow_or_raise_auth_failed")
    def test_shared_scheme_is_read_only_outside_system_even_with_iam(self, authorize):
        request = _make_request({"template_type": "common", "template_id": self.shared.pk})
        request.query_params = {}
        with self.assertRaises(PermissionDenied):
            SchemeEditPermission.scheme_allow_or_raise_auth_failed(request, action="edit")
        authorize.assert_not_called()
        SchemeEditPermission.scheme_allow_or_raise_auth_failed(request, action="view")
        request.user.tenant_id = "system"
        SchemeEditPermission.scheme_allow_or_raise_auth_failed(request, action="edit")
        self.assertEqual(authorize.call_count, 2)

    def project_flow(self, project, tree=None, **kwargs):
        definition = PipelineTemplate.objects.create_model(
            tree or _dummy_pipeline_tree(), name="project", creator="alice"
        )
        return TaskTemplate.objects.create(project=project, pipeline_template=definition, **kwargs)

    @staticmethod
    def with_child(child, source="project", schemes=None):
        tree = _dummy_pipeline_tree()
        tree["flows"]["f1"]["target"] = "sub"
        tree["flows"]["f2"] = {"id": "f2", "source": "sub", "target": "e1"}
        tree["end_event"]["incoming"] = "f2"
        tree["activities"]["sub"] = {
            "name": "child",
            "version": child.version,
            "incoming": "f1",
            "outgoing": "f2",
            "type": "SubProcess",
            "id": "sub",
            "optional": False,
            "template_source": source,
            "template_id": child.pipeline_template_id,
            "constants": {},
            "scheme_id_list": schemes or [],
        }
        return tree

    def test_project_children_checked_at_save_and_expansion(self):
        same_tenant = Project.objects.create(name="another", tenant_id="tenant-a", creator="alice", bk_biz_id=103)
        for project, deleted in [
            (self.project, False),
            (same_tenant, False),
            (self.other, False),
            (self.project, True),
        ]:
            child = self.project_flow(project, is_deleted=deleted)
            submitted = self.with_child(child)
            submitted["activities"]["sub"]["template_id"] = str(child.pk)
            if project == self.project and not deleted:
                CommonTemplate.objects.validate_subprocess_scope(submitted, "tenant-a", None, project=self.project)
                tree = self.with_child(child)
                PipelineTemplateWebWrapper.unfold_subprocess(tree, TaskTemplate, project=self.project)
                self.assertIn("pipeline", tree["activities"]["sub"])
                continue
            with self.assertRaises(ValueError):
                CommonTemplate.objects.validate_subprocess_scope(submitted, "tenant-a", None, project=self.project)
            with self.assertRaises(PipelineException):
                PipelineTemplateWebWrapper.unfold_subprocess(self.with_child(child), TaskTemplate, project=self.project)

    def test_nested_project_child_checked_against_execution_project(self):
        child = self.project_flow(self.project)
        foreign = self.project_flow(self.other)
        nested = self.with_child(foreign)
        nested["activities"]["sub"]["template_id"] = str(foreign.pk)
        with patch.object(TaskTemplate, "get_pipeline_tree_by_version", return_value=nested):
            with self.assertRaises(PipelineException):
                PipelineTemplateWebWrapper.unfold_subprocess(self.with_child(child), TaskTemplate, project=self.project)

    @staticmethod
    def make_scheme(flow):
        return TemplateScheme.objects.create(
            template=flow.pipeline_template, name="scheme", unique_id=flow.pipeline_template_id, data="[]"
        )

    def test_scheme_ownership_preview_nested_and_clocked(self):
        flow = self.project_flow(self.project)
        local = self.make_scheme(flow)
        unrelated = self.make_scheme(self.private)
        for ids in ([unrelated.pk], [local.pk, unrelated.pk], [unrelated.pk + 1000]):
            with self.assertRaises(DjangoValidationError):
                preview_template_tree_with_schemes(flow, "", ids)
            with self.assertRaises(DjangoValidationError):
                PipelineTemplateWebWrapper.unfold_subprocess(
                    self.with_child(flow, schemes=ids), TaskTemplate, project=self.project
                )
            with self.assertRaises(DjangoValidationError):
                parse_exclude_task_nodes_id_from_params(_dummy_pipeline_tree(), {"template_schemes_id": ids}, flow)
        for ids in ([], [0], [str(local.pk)], [local.pk]):
            self.assertIn("pipeline_tree", preview_template_tree_with_schemes(flow, "", ids))
        self.assertEqual(
            parse_exclude_task_nodes_id_from_params(_dummy_pipeline_tree(), {"template_schemes_id": [local.pk]}, flow),
            [],
        )
        shared_scheme = self.make_scheme(self.shared)
        tree = self.with_child(self.shared, "common", [shared_scheme.pk])
        PipelineTemplateWebWrapper.unfold_subprocess(tree, TaskTemplate, project=self.project)
        self.assertIn("pipeline", tree["activities"]["sub"])

    def test_batch_schemes_keep_source_and_template_separate(self):
        project_flow = self.project_flow(self.project, pk=self.shared.pk)
        items = []
        for flow, source in [(project_flow, "project"), (self.shared, "common"), (self.local, "common")]:
            items.append(
                {
                    "id": flow.pk,
                    "version": flow.version,
                    "template_source": source,
                    "scheme_id_list": [self.make_scheme(flow).pk],
                }
            )
        request = _make_request({"project_id": self.project.pk, "template_list": items})
        result = BatchTemplateFormWithSchemesView().post(request).data
        self.assertTrue(result["result"], result)
        for item in items:
            forms = result["data"][item["id"]]
            current = [f for f in forms if f["is_current"] and f["template_source"] == item["template_source"]]
            self.assertEqual([f["scheme_id_list"] for f in current], [item["scheme_id_list"]])
        items[0]["scheme_id_list"] = items[1]["scheme_id_list"]
        self.assertFalse(BatchTemplateFormWithSchemesView().post(request).data["result"])

    def test_repeated_child_keeps_each_scheme_selection(self):
        flow = self.project_flow(self.project)
        scheme = self.make_scheme(flow)
        item = {"id": flow.pk, "version": flow.version, "template_source": "project"}
        items = [dict(item, scheme_id_list=ids) for ids in ([], [scheme.pk], [scheme.pk])]
        request = _make_request({"project_id": self.project.pk, "template_list": items})
        result = BatchTemplateFormWithSchemesView().post(request).data
        self.assertTrue(result["result"], result)
        self.assertCountEqual([form["scheme_id_list"] for form in result["data"][flow.pk]], [[], [scheme.pk]])

    def test_same_id_periodic_version_filter_uses_template_source(self):
        flow = self.project_flow(self.project, pk=self.shared.pk)
        project_task = self.make_schedule(self.shared)
        shared_task = self.make_schedule(self.shared)
        PeriodicTask.objects.filter(pk=project_task.pk).update(template_source="project", template_version=flow.version)
        tasks = PeriodicTask.objects.filter(pk__in=[project_task.pk, shared_task.pk])
        with patch.object(CommonTemplate, "version", new_callable=PropertyMock, return_value="new-version"):
            for expired, expected in [("false", project_task.pk), ("true", shared_task.pk)]:
                filtered = PeriodicTaskFilter({"template_expired": expired}, queryset=tasks, request=_make_request({}))
                self.assertEqual(list(filtered.qs.values_list("pk", flat=True)), [expected])

    @patch("gcloud.iam_auth.v3.client_for")
    @patch("gcloud.iam_auth.v4.IAMV4Client")
    def test_yaml_export_preserves_same_id_common_child_and_project_parent(self, v4, v3):
        flow = self.project_flow(self.project, tree=self.with_child(self.shared, "common"), pk=self.shared.pk)
        request = _make_request(
            {"template_type": "project", "project_id": self.project.pk, "template_id_list": [flow.pk], "is_full": False}
        )
        raw_view = unwrap(template_base_api.export_yaml_templates.cls.post)
        exported = TaskTemplate.objects.export_templates([flow.pk], project_id=self.project.pk, for_yaml=True)
        self.assertEqual(set(exported["template"]), {flow.pipeline_template_id, self.shared.pipeline_template_id})
        request.user.username = "bob"
        v4.return_value.list_authorized_resources.return_value = []
        for allowed in (False, True):
            decisions = {str(flow.pk): allowed}
            v3.return_value.batch_is_allowed.return_value = decisions
            v4.return_value.direct_auth_by_resources.return_value = decisions
            if not allowed:
                with self.assertRaises(MultiAuthFailedException):
                    raw_view(None, request)
            else:
                response = raw_view(None, request)
        docs = {doc["meta"]["name"]: doc for doc in yaml.safe_load_all(response.content)}
        self.assertEqual(set(docs), {"project", "shared"})
        sub = next(node for node in docs["project"]["spec"]["nodes"] if node["type"] == "SubProcess")
        self.assertEqual(sub["template_id"], docs["shared"]["meta"]["id"])

    @patch("gcloud.template_base.models.batch_create.send")
    def test_dat_override_only_restores_deleted_flows_in_original_project(self, _batch):
        other = Project.objects.create(name="another", tenant_id=self.project.tenant_id, creator="alice", bk_biz_id=103)
        flow = self.project_flow(self.project)
        data = TaskTemplate.objects.export_templates([flow.pk], project_id=self.project.pk)
        data = json.loads(json.dumps(data, cls=DjangoJSONEncoder))
        TaskTemplate.objects.filter(pk=flow.pk).update(is_deleted=True)
        for project in (other, self.other, self.project):
            allowed = project == self.project
            result = TaskTemplate.objects.import_templates(deepcopy(data), True, project_id=project.pk, operator="bob")
            self.assertEqual(result["result"], allowed, result)
            flow.refresh_from_db()
            self.assertEqual(flow.project_id, self.project.pk)
            self.assertEqual(flow.is_deleted, not allowed)

    @patch("gcloud.template_base.models.batch_create.send")
    def test_dat_copy_preserves_project_and_common_flow_with_same_id(self, _batch):
        flow = self.project_flow(self.project, tree=self.with_child(self.shared, "common"), pk=self.shared.pk)
        dst = Project.objects.create(name="copy", tenant_id="tenant-a", creator="alice", bk_biz_id=103)
        data = TaskTemplate.objects.export_templates([flow.pk], project_id=self.project.pk)
        self.assertEqual(data["template"][flow.pk]["pipeline_template_id"], flow.pipeline_template_id)
        self.assertEqual(len(data["template"]), 2)
        # 跨项目复制直接传递导出结果，DAT 导入后字典键为字符串。
        for package in (deepcopy(data), json.loads(json.dumps(data, cls=DjangoJSONEncoder))):
            self.assertFalse(TaskTemplate.objects.import_operation_check(package, dst.pk)["can_override"])
            result = TaskTemplate.objects.import_templates(package, False, project_id=dst.pk, operator="bob")
            self.assertTrue(result["result"], result)
            copied = TaskTemplate.objects.filter(project=dst, pk__in=result["data"]["flows"])
            parent = copied.get(pipeline_template__name="project")
            child = copied.get(pipeline_template__name="shared")
            sub = next(iter(parent.pipeline_template.data["activities"].values()))
            self.assertEqual(sub["template_id"], child.pipeline_template_id)

    @patch("gcloud.template_base.models.batch_create.send")
    def test_dat_copy_remaps_selected_child_scheme_and_optional_nodes(self, _batch):
        child = self.project_flow(self.project, tree=_build_two_node_tree())
        selected = self.make_scheme(child)
        selected.data = json.dumps(["act_1", "act_2"])
        selected.save()
        TemplateScheme.objects.create(template=child.pipeline_template, name="unused", unique_id="unused", data="[]")
        parent = self.project_flow(self.project, tree=self.with_child(child, schemes=[str(selected.pk)]))
        dst = Project.objects.create(name="copy", tenant_id=self.project.tenant_id, creator="alice", bk_biz_id=103)
        data = TaskTemplate.objects.export_templates([parent.pk], project_id=self.project.pk)
        # 跨项目复制与 DAT 文件导入分别使用原始字典与序列化后的字典。
        for package in (deepcopy(data), json.loads(json.dumps(data, cls=DjangoJSONEncoder))):
            result = TaskTemplate.objects.import_templates(package, False, project_id=dst.pk, operator="bob")
            self.assertTrue(result["result"], result)
            copies = TaskTemplate.objects.filter(project=dst, pk__in=result["data"]["flows"])
            scheme = TemplateScheme.objects.get(template__in=[f.pipeline_template for f in copies])
            copied_parent = copies.exclude(pipeline_template=scheme.template).get()
            tree = copied_parent.pipeline_template.data
            sub = next(iter(tree["activities"].values()))
            self.assertEqual(sub["scheme_id_list"], [scheme.pk])
            self.assertNotEqual(scheme.pk, selected.pk)
            PipelineTemplateWebWrapper.unfold_subprocess(tree, TaskTemplate, project=dst)
            self.assertCountEqual(json.loads(scheme.data), sub["pipeline"]["activities"])
            self.assertEqual(len(sub["pipeline"]["activities"]), 2)

        # 老包缺方案时不能用原 ID，也不能默认全选。
        data["pipeline_template_data"]["template"][child.pipeline_template_id].pop("schemes")
        result = TaskTemplate.objects.import_templates(data, False, project_id=dst.pk, operator="bob")
        self.assertFalse(result["result"])
        self.assertEqual(TaskTemplate.objects.filter(project=dst).count(), 4)

        # 占位值不是方案主键，不能将它写入方案关联表。
        tree = data["pipeline_template_data"]["template"][parent.pipeline_template_id]["tree"]
        next(iter(tree["activities"].values()))["scheme_id_list"] = ["0"]
        result = TaskTemplate.objects.import_templates(data, False, project_id=dst.pk, operator="bob")
        self.assertTrue(result["result"], result)
        for flow in TaskTemplate.objects.filter(pk__in=result["data"]["flows"]):
            for node in flow.pipeline_template.data["activities"].values():
                if node["type"] == "SubProcess":
                    self.assertEqual(node["scheme_id_list"], [])

    def scheme_pair(self):
        child = self.project_flow(self.project, tree=_build_two_node_tree())
        scheme = self.make_scheme(child)
        scheme.data = json.dumps(["act_1"])
        scheme.save()
        tree = self.with_child(child, schemes=[str(scheme.pk)])
        node = tree["activities"]["sub"]
        node["always_use_latest"] = True
        node["constants"] = deepcopy(child.pipeline_template.data["constants"])
        node["constants"]["${visible_var}"]["value"] = "parent-input"
        node["constants"]["${hidden_var}"]["value"] = "ignored-on-reuse"
        return child, scheme, self.project_flow(self.project, tree=tree)

    def assert_imported_selection(self, parent, *, reused=False):
        parent.refresh_from_db()
        tree = parent.pipeline_template.data
        sub = next(iter(tree["activities"].values()))
        PipelineTemplateWebWrapper.unfold_subprocess(tree, TaskTemplate, project=self.project)
        self.assertEqual([node["name"] for node in sub["pipeline"]["activities"].values()], ["node_1"])
        self.assertTrue(sub["always_use_latest"])
        constants = sub["pipeline"]["constants"]
        self.assertEqual(constants["${visible_var}"]["value"], "parent-input")
        if reused:
            self.assertEqual(constants["${hidden_var}"]["value"], "default_hidden")
        return sub["scheme_id_list"]

    @patch("gcloud.template_base.models.batch_create.send")
    def test_dat_override_restores_selection_without_repurposing_existing_schemes(self, _batch):
        child, scheme, parent = self.scheme_pair()
        data = TaskTemplate.objects.export_templates([parent.pk], project_id=self.project.pk)
        data = json.loads(json.dumps(data, cls=DjangoJSONEncoder))
        scheme.data = json.dumps(["act_1", "act_2"])
        scheme.save()
        for _ in range(2):
            result = TaskTemplate.objects.import_templates(
                deepcopy(data), True, project_id=self.project.pk, operator="bob"
            )
            self.assertTrue(result["result"], result)
            self.assertNotEqual(self.assert_imported_selection(parent), [scheme.pk])
            self.assertEqual(TemplateScheme.objects.filter(template=child.pipeline_template).count(), 2)
        scheme.refresh_from_db()
        self.assertEqual(json.loads(scheme.data), ["act_1", "act_2"])
        # 目标库同号方案属于其他定义时也不可沿用该 ID。
        TemplateScheme.objects.filter(pk=scheme.pk).update(template=self.local.pipeline_template)
        result = TaskTemplate.objects.import_templates(data, True, project_id=self.project.pk, operator="bob")
        self.assertTrue(result["result"], result)
        self.assertNotEqual(self.assert_imported_selection(parent), [scheme.pk])

    @patch("gcloud.template_base.models.batch_create.send")
    def test_dat_override_validates_legacy_and_stale_schemes_before_committing(self, _batch):
        child, scheme, parent = self.scheme_pair()
        data = TaskTemplate.objects.export_templates([parent.pk], project_id=self.project.pk)
        data = json.loads(json.dumps(data, cls=DjangoJSONEncoder))
        definition = data["pipeline_template_data"]["template"][child.pipeline_template_id]
        definition["schemes"][0]["data"] = json.dumps(["deleted-node"])
        definition["name"] = "should-not-be-saved"

        def override():
            return TaskTemplate.objects.import_templates(
                deepcopy(data), True, project_id=self.project.pk, operator="bob"
            )

        self.assertFalse(override()["result"])
        definition["schemes"][0]["data"] = scheme.data
        refs = data["pipeline_template_data"].pop("refs")
        data["pipeline_template_data"]["refs"] = {}
        self.assertIn("引用关系", override()["message"])
        data["pipeline_template_data"]["refs"] = refs
        child.refresh_from_db()
        self.assertEqual(child.name, "project")
        definition.pop("schemes")
        self.assertTrue(override()["result"])
        self.assertEqual(self.assert_imported_selection(parent), [scheme.pk])
        TemplateScheme.objects.filter(pk=scheme.pk).update(template=self.local.pipeline_template)
        self.assertFalse(override()["result"])

    def test_yaml_repeated_public_child_keeps_each_input_and_variable_reference(self):
        child = CommonTemplate.objects.create(
            tenant_id="tenant-a",
            pipeline_template=PipelineTemplate.objects.create_model(
                _build_two_node_tree(), name="local", creator="alice"
            ),
        )
        tree = _build_two_node_tree()
        inputs = ["first", "${visible_var}"]
        for node, value in zip(tree["activities"].values(), inputs):
            del node["component"]
            constants = deepcopy(child.pipeline_tree["constants"])
            constants["${visible_var}"]["value"] = value
            constants["${hidden_var}"]["value"] = "untrusted"
            node.update(type="SubProcess", template_id="child", constants=constants)
        items = [
            dict(
                id=key,
                name=key,
                description="",
                pipeline_tree=pipeline,
                template_kwargs={"project_id": self.project.pk},
                override_template_id=None,
                refer_template_config=reference,
            )
            for key, pipeline, reference in [
                ("child", _build_two_node_tree(), {"template_type": "common", "template_id": child.pk}),
                ("parent", tree, None),
            ]
        ]
        result = TemplateImporter(TaskTemplate).import_template(
            "bob", items, self.project.pk, tenant_id=self.project.tenant_id
        )
        self.assertTrue(all(row["result"] for row in result["data"]), result)
        saved = result["data"][-1]["data"].pipeline_template.data
        PipelineTemplateWebWrapper.unfold_subprocess(saved, TaskTemplate, project=self.project)
        constants = [act["pipeline"]["constants"] for act in saved["activities"].values()]
        self.assertEqual([fields["${visible_var}"]["value"] for fields in constants], inputs)
        self.assertEqual([fields["${hidden_var}"]["value"] for fields in constants], ["default_hidden"] * 2)

    def test_yaml_roundtrip_schemes_and_reused_inputs(self):
        child, scheme, parent = self.scheme_pair()
        data = TaskTemplate.objects.export_templates([parent.pk], project_id=self.project.pk, for_yaml=True)
        handler = YamlSchemaConverterHandler("v1")
        docs = handler.convert(data)["data"]
        text = yaml.safe_dump_all(docs, allow_unicode=True, sort_keys=False)
        shared = CommonTemplate.objects.create(
            tenant_id="system",
            tenant_mode="global",
            pipeline_template=PipelineTemplate.objects.create_model(
                _build_two_node_tree(), name="global", creator="alice"
            ),
        )
        existing = self.make_scheme(shared)
        existing.data = scheme.data
        existing.save()

        def load(reuse, override):
            converted = handler.reconvert(list(yaml.safe_load_all(text)))["data"]
            items = []
            for key in converted["template_order"]:
                template = converted["templates"][key]
                is_parent = key == converted["template_order"][-1]
                items.append(
                    dict(
                        id=key,
                        name=key,
                        description="",
                        pipeline_tree=template["tree"],
                        template_kwargs={"project_id": self.project.pk},
                        override_template_id=parent.pk if override and is_parent else None,
                        refer_template_config=(
                            {"template_type": "common", "template_id": shared.pk} if reuse and not is_parent else None
                        ),
                    )
                )
            return TemplateImporter(TaskTemplate).import_template(
                "bob", items, self.project.pk, self.project.bk_biz_id, tenant_id=self.project.tenant_id
            )

        for reuse, override in [(False, False), (True, False), (True, True)]:
            result = load(reuse, override)
            self.assertTrue(all(row["result"] for row in result["data"]), result)
            ids = self.assert_imported_selection(result["data"][-1]["data"], reused=reuse)
            if reuse:
                self.assertEqual(ids, [existing.pk])
            else:
                self.assertNotEqual(ids, [scheme.pk])
        # 仅缺少必选节点时实际执行范围仍然一致，可以复用。
        existing.data = "[]"
        existing.save()
        result = load(True, True)
        self.assertEqual(self.assert_imported_selection(result["data"][-1]["data"], reused=True), [existing.pk])
        existing.data = json.dumps(["act_1", "act_2"])
        existing.save()
        failed = load(True, True)
        self.assertFalse(failed["data"][-1]["result"])
        self.assertEqual(TemplateScheme.objects.filter(template=shared.pipeline_template).count(), 1)

    @patch("gcloud.apigw.views.get_common_template_list.get_common_flow_allowed_actions_for_user", return_value={})
    def test_broken_global_definition_skipped_in_resource_and_gateway_lists(self, _actions):
        CommonTemplate.objects.filter(pk=self.shared.pk).update(pipeline_template=None)
        for tenant, expected in [("tenant-a", {self.local.pk, self.legacy.pk}), ("tenant-b", {self.legacy.pk})]:
            request = _make_request({}, tenant_id=tenant)
            request.GET = {}
            request.tz = timezone.get_current_timezone()
            response = unwrap(get_common_template_list)(request)
            self.assertEqual({row["id"] for row in response["data"]}, expected)
            provider = PROVIDERS["common_flow"]
            listing = provider.list_instance(tenant, page_size=97)
            self.assertEqual({int(row["id"]) for row in listing["results"]}, expected)
            options = SimpleNamespace(parent=None, search={}, resource_type_chain=[])
            rows = Provider(provider).list_instance(options, None, bk_tenant_id=tenant).results
            self.assertEqual({int(row["id"]) for row in rows}, expected)

    def test_periodic_update_count_matches_filter_with_same_id_and_missing_definition(self):
        flow = self.project_flow(self.project, tree=_build_two_node_tree(), pk=self.shared.pk)
        project_task = self.make_schedule(self.shared)
        self.make_schedule(self.shared)
        tasks = PeriodicTask.objects.filter(project=self.project)

        def check(expected):
            request = _make_request({})
            response = unwrap(get_period_tasks_with_expired_template)(request, self.project.pk)
            self.assertEqual(json.loads(response.content)["data"], expected)
            filtered = PeriodicTaskFilter({"template_expired": "true"}, queryset=tasks, request=request)
            self.assertEqual(list(filtered.qs.values_list("pk", flat=True)), expected)

        tasks.filter(pk=project_task.pk).update(template_source="project", template_version=flow.version)
        check([])
        tasks.filter(pk=project_task.pk).update(template_version=self.shared.version)
        check([project_task.pk])
        CommonTemplate.objects.filter(pk=self.shared.pk).update(pipeline_template=None)
        check([project_task.pk])

    def test_yaml_override_reuses_common_child_even_with_same_template_id(self):
        self.project_flow(self.project, pk=self.local.pk)
        parent = self.project_flow(self.project)

        def doc(name, *nodes):
            start = {"id": "start", "type": "EmptyStartEvent"}
            end = {"id": "end", "type": "EmptyEndEvent"}
            return {"schema_version": "v1", "meta": {"id": name, "name": name}, "spec": {"nodes": [start, *nodes, end]}}

        sub = {"type": "SubProcess", "id": "sub", "name": "subproc", "template_id": "child"}
        converted = YamlSchemaConverterHandler("v1").reconvert([doc("child"), doc("parent", sub)])["data"]
        data = [
            {
                "id": key,
                "name": key,
                "pipeline_tree": converted["templates"][key]["tree"],
                "override_template_id": parent.pk if key == "parent" else None,
                "refer_template_config": (
                    {"template_type": "common", "template_id": self.local.pk} if key == "child" else None
                ),
                "description": "",
            }
            for key in converted["template_order"]
        ]
        result = TemplateImporter(TaskTemplate).import_template(
            "alice", data, self.project.pk, self.project.bk_biz_id, tenant_id=self.project.tenant_id
        )
        self.assertTrue(result["data"][-1]["result"], result)
        parent.refresh_from_db()
        sub = next(iter(parent.pipeline_template.data["activities"].values()))
        self.assertEqual(sub["template_id"], self.local.pipeline_template_id)
        self.assertEqual(sub["template_source"], "common")

    @patch("gcloud.template_base.apis.drf.permission.allow_or_raise_auth_failed")
    def test_scheme_names_are_scoped_to_pipeline_and_legacy_ids_are_stable(self, _authorize):
        project_flow = self.project_flow(self.project, pk=self.local.pk)
        view = TemplateSchemeViewSet()
        view.format_kwarg = None
        for owner in (self.local, project_flow):
            scope = {"template_type": "common"} if owner == self.local else {"project_id": self.project.pk}
            req = _make_request({"template_id": owner.pk, "name": "same", "data": "[]", **scope}, username="bob")
            req.query_params = {}
            SchemeEditPermission.scheme_allow_or_raise_auth_failed(req, action="edit")
            self.assertEqual(req.scheme_template, owner)
            view.request = req
            self.assertEqual(view.create(req).status_code, 201)
            existing = TemplateScheme.objects.get(template=owner.pipeline_template)
            req.scheme_params = {
                "schemes": [{"id": existing.pk, "name": "renamed", "data": "[]"}, {"name": "batch", "data": "[]"}]
            }
            self.assertEqual(view.batch_operate(req).status_code, 200)
            self.assertCountEqual(
                TemplateScheme.objects.filter(template=owner.pipeline_template).values_list("name", flat=True),
                ["renamed", "batch"],
            )

        legacy_id = f"{project_flow.pk}-legacy"
        legacy = TemplateScheme.objects.create(
            template=project_flow.pipeline_template, unique_id=legacy_id, name="legacy", data="[]"
        )
        req.data = {"name": "legacy", "data": '["node"]'}
        with self.assertRaises(ValidationError):
            view.create(req)
        with patch.object(view, "get_object", return_value=legacy):
            self.assertEqual(view.update(req).status_code, 200)
        legacy.refresh_from_db()
        self.assertEqual(legacy.unique_id, legacy_id)
        self.assertEqual(legacy.data, req.data["data"])
        req.scheme_params = {
            "schemes": list(
                TemplateScheme.objects.filter(template=project_flow.pipeline_template).values("id", "name", "data")
            )
        }
        self.assertEqual(view.batch_operate(req).status_code, 200)
        legacy.refresh_from_db()
        self.assertEqual(legacy.unique_id, legacy_id)

    def test_yaml_external_subprocess_constants_are_scoped_by_source(self):
        self.project_flow(self.project, pk=self.shared.pk)
        sub = {"type": "SubProcess", "template_id": self.shared.pk, "name": "sub"}
        nodes = [
            {"id": "start", "type": "EmptyStartEvent", "next": ["a"]},
            dict(sub, id="a", next=["b"]),
            dict(sub, id="b", template_source="common", next=["end"]),
            {"id": "end", "type": "EmptyEndEvent"},
        ]
        doc = {"schema_version": "v1", "meta": {"id": "main", "name": "parent"}, "spec": {"nodes": nodes}}

        def tree(key):
            return {"constants": {key: {"name": key, "source_type": "custom", "value": key}}}

        converter = YamlSchemaConverterHandler("v1")
        with patch.object(
            TaskTemplate, "pipeline_tree", new_callable=PropertyMock, return_value=tree("project")
        ), patch.object(CommonTemplate, "pipeline_tree", new_callable=PropertyMock, return_value=tree("common")):
            result = converter.reconvert([doc], template_model_cls=TaskTemplate, project_id=self.project.pk)
        activities = result["data"]["templates"]["main"]["tree"]["activities"]
        for node in activities.values():
            self.assertEqual(list(node["constants"]), [node.get("template_source", "project")])
        self.assertEqual(len(activities), 2)
        # 私有公共流程不可见时，不能改用同 ID 的项目流程。
        CommonTemplate.objects.filter(pk=self.shared.pk).update(tenant_mode="single")
        with self.assertRaises(ValueError):
            converter.reconvert([doc], template_model_cls=TaskTemplate, project_id=self.project.pk)

    def test_gateway_create_and_start_uses_authorized_template_source(self):
        tenant = "tenant-a" if settings.ENABLE_MULTI_TENANT_MODE else "default"
        self.project.tenant_id = tenant
        self.project.save()
        flow = self.project_flow(self.project, pk=self.shared.pk)
        request = _make_request({}, username="bob", tenant_id=tenant)
        request.project = self.project
        request.is_trust = False
        request.app = SimpleNamespace(**{settings.APIGW_MANAGER_APP_CODE_KEY: "test"})
        for source in ("business", "project", " common ", None):
            params = {"name": "task"}
            if source is not None:
                params["template_source"] = source
            request.body = json.dumps(params)
            self.assertTrue(CreateTaskValidator().validate(request)[0])
            with patch("gcloud.iam_auth.view_interceptors.apigw.create_task.PermissionService") as service:
                CreateTaskInterceptor().process(request, template_id=flow.pk)
                if source == " common ":
                    checks = service.return_value.require_all.call_args.args[2]
                    self.assertEqual(
                        [c.action_id for c in checks],
                        [IAMMeta.COMMON_FLOW_CREATE_TASK_ACTION, IAMMeta.PROJECT_COMMON_CREATE_TASK_ACTION],
                    )
                else:
                    check = service.return_value.require.call_args.args[2]
                    self.assertEqual(check.action_id, IAMMeta.FLOW_CREATE_TASK_ACTION)
            with patch(
                "gcloud.apigw.views.create_and_start_task.resolve_exclude_task_nodes_id",
                side_effect=TaskNodeSelectionValidationError("stop before execution"),
            ) as select:
                unwrap(create_and_start_task)(request, flow.pk, self.project.pk)
                self.assertEqual(select.call_args.args[0], self.shared if source == " common " else flow)
        for invalid in ("", "unknown", None, [], 1):
            request.body = json.dumps({"template_source": invalid})
            self.assertFalse(CreateTaskValidator().validate(request)[0])

    def test_default_scheme_create_and_update_require_all_schemes_to_belong_to_flow(self):
        flow = self.project_flow(self.project, pk=self.shared.pk)
        own = self.make_scheme(flow)
        foreign = self.make_scheme(self.shared)
        view = DefaultTemplateSchemeViewSet()
        view.request = SimpleNamespace(scheme_template=flow)
        params = {"template_id": flow.pk, "project_id": self.project.pk}

        def save(ids, instance=None):
            serializer = view.serializer_class(instance, data=dict(params, scheme_ids=ids))
            serializer.is_valid(raise_exception=True)
            if instance:
                view.perform_update(serializer)
            else:
                view.perform_create(serializer)
            return serializer.instance

        with self.assertRaises(ValidationError):
            save([foreign.pk])
        default = save([str(own.pk)])
        for invalid in ([own.pk, foreign.pk], [foreign.pk + 100], ["bad"]):
            with self.assertRaises(ValidationError):
                save(invalid, default)
        default.refresh_from_db()
        self.assertEqual(default.default_scheme_ids, str(own.pk))
        self.assertEqual(save([], default).default_scheme_ids, "")

    def test_project_export_rejects_foreign_children(self):
        for child, source in [(self.project_flow(self.other), "project"), (self.private, "common")]:
            flow = self.project_flow(self.project, tree=self.with_child(child, source))
            with self.assertRaises(FlowExportError):
                TaskTemplate.objects.export_templates([flow.pk], project_id=self.project.pk, for_yaml=True)

    def test_unfold_checks_actual_project_and_binds_global_child(self):
        def parent(child):
            tree = _dummy_pipeline_tree()
            tree["activities"]["a"] = {
                "type": "SubProcess",
                "template_source": "common",
                "template_id": child.pipeline_template_id,
                "constants": {},
            }
            return tree

        template = parent(self.shared)
        with patch.object(CommonTemplate, "bind_business", autospec=True) as bind:
            PipelineTemplateWebWrapper.unfold_subprocess(template, TaskTemplate, project=self.project)
        self.assertEqual(bind.call_args.args[0], self.shared)
        self.assertEqual(bind.call_args.args[2], self.project)
        self.assertIn("pipeline", template["activities"]["a"])
        with self.assertRaisesRegex(PipelineException, "Common subprocess is unavailable"):
            PipelineTemplateWebWrapper.unfold_subprocess(parent(self.private), TaskTemplate, project=self.project)

    def test_trusted_gateway_cannot_modify_shared_notifications(self):
        request = _make_request({})
        request.is_trust = True
        request.project = self.project
        request.body = json.dumps({"common": True, "notify_type": {"success": ["mail"]}})
        result = unwrap(modify_template_notify)(request, self.shared.pk, self.project.pk)
        self.assertFalse(result["result"])
        self.assertEqual(result["code"], err_code.CONTENT_NOT_EXIST.code)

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

    def test_batch_never_sends_foreign_private_metadata_to_iam(self):
        ids = [self.shared.pk, self.private.pk]
        resources = res_factory.resources_list_for_common_flows(ids, "tenant-a")
        self.assertEqual([r.id for r, in resources], [str(self.shared.pk)])
        with self.assertRaises(MultiAuthFailedException):
            BatchTemplateFormWithSchemesPermissions().is_allowed_batch_view_flow(_make_request({}), "common", ids)

    def test_shared_export_and_full_id_selection(self):
        @template_base_api.is_full_param_process(CommonTemplate, project_related=False)
        def collect(request):
            return set(request.data["template_id_list"])

        ids = collect(_make_request({"is_full": True, "template_id_list": []}))
        self.assertEqual(ids, {self.shared.pk, self.local.pk, self.legacy.pk})
        data = CommonTemplate.objects.export_templates([self.shared.pk], tenant_id="tenant-a")
        self.assertEqual(set(data["template"]), {self.shared.pk})

    @patch("gcloud.template_base.models.BaseTemplateManager.export_templates")
    def test_export_rejects_hidden_legacy_child(self, export):
        export.return_value = {
            "pipeline_template_data": {
                "template": {self.shared.pipeline_template_id: {}, self.private.pipeline_template_id: {}}
            }
        }
        with self.assertRaises(FlowExportError):
            CommonTemplate.objects.export_templates([self.shared.pk], tenant_id="tenant-a")

    def test_shared_proxy_forbidden_on_save_and_execution_including_subprocess(self):
        tree = _build_two_node_tree(act1_proxy="alice")
        serializer = CreateCommonTemplateSerializer(context={"request": _make_request({}, tenant_id="system")})
        value = serializer.validate_pipeline_tree(json.dumps(tree))
        attrs = {"pipeline_tree": value, "extra_info": {"project_scope": ["*"]}}
        self.assertEqual(serializer.validate(dict(attrs))["tenant_mode"], "single")
        with self.assertRaises(ValidationError):
            serializer.validate(dict(attrs, tenant_mode="global"))
        nested = {"activities": {"child": {"type": "SubProcess", "pipeline": tree}}}
        for saved in (tree, nested):
            with self.assertRaises(PipelineException):
                self.legacy.bind_business(saved, self.project)
        self.local.bind_business(tree, self.project)
        self.assertEqual(tree["activities"]["act_1"]["executor_proxy"], "alice")

    def test_shared_business_binding_matches_web_and_api(self):
        key = "${visible_var}"
        tree = _build_two_node_tree()
        tree["constants"][key].update(source_tag="job.bk_biz_id", value=11)
        hidden = "${hidden_var}"
        tree["constants"][hidden] = dict(tree["constants"][key], key=hidden, show_type="hide")
        ref = "${biz_ref}"
        tree["constants"][ref] = dict(tree["constants"][hidden], key=ref, value=key)
        tree["activities"]["act_1"]["component"]["data"]["biz_ref"] = {"hook": True, "value": ref}
        submitted = deepcopy(tree)
        submitted["constants"][ref]["value"] = 333
        submitted["constants"][key]["value"] = 222
        serializer = CreateTaskFlowInstanceSerializer(context={"request": _make_request({}, username="bob")})
        with patch.object(CommonTemplate, "get_pipeline_tree_by_version", return_value=tree):
            web = serializer.validate(
                {
                    "template_source": "common",
                    "template": self.shared,
                    "project": self.project,
                    "pipeline_tree": submitted,
                }
            )["pipeline_tree"]
        with patch.object(TaskFlowInstanceManager, "create_pipeline_instance") as create:
            TaskFlowInstanceManager.create_pipeline_instance_exclude_task_nodes(
                self.shared,
                {"execution_project": self.project},
                constants={key: 222, hidden: "${other}", ref: 333},
                exclude_task_nodes_id=[],
                appointed_pipeline_tree=deepcopy(tree),
            )
        for resolved in (web, create.call_args.kwargs["pipeline_tree"]):
            self.assertEqual(resolved["constants"][key]["value"], 222)
            self.assertEqual(resolved["constants"][hidden]["value"], 101)
            self.assertEqual(resolved["constants"][ref]["value"], key)
        tree["constants"][hidden]["value"] = key
        self.shared.bind_business(tree, self.project)
        self.assertEqual(tree["constants"][key]["value"], 101)
        self.assertEqual(tree["constants"][hidden]["value"], key)

    def test_project_import_keeps_original_business_reset_rules(self):
        tree = _dummy_pipeline_tree()
        tree["constants"] = {"ref": {"source_tag": "job.bk_biz_id", "value": "${current}"}}
        data = {"pipeline_template_data": {"template": {"x": {"tree": tree}}}}
        TaskTemplate.objects._reset_biz_selector_value(data, 101)
        self.assertEqual(tree["constants"]["ref"]["value"], "${current}")
        fields = {"biz_cc_id": {"hook": False, "value": 11}, "bk_biz_id": {"hook": False, "value": 22}}
        tree["activities"]["job"] = {"type": "ServiceActivity", "component": {"data": fields}}
        TaskTemplate.objects._reset_biz_selector_value(data, 101)
        self.assertEqual(fields["biz_cc_id"]["value"], 101)
        self.assertEqual(fields["bk_biz_id"]["value"], 22)
        self.assertEqual(tree["constants"]["ref"]["value"], 101)

    def test_fixed_chat_group_is_rejected_on_shared_templates_only(self):
        request = _make_request({}, tenant_id="system")
        request.project = self.project
        serializer = CreateCommonTemplateSerializer(context={"request": request})
        attrs = {"extra_info": {"project_scope": ["*"]}, "pipeline_tree": json.dumps(_dummy_pipeline_tree())}
        gateway = TemplateNotifyUpdateSerializer(self.shared, context={"request": request})
        for event in ("success", "fail", "pending_processing"):
            receivers = json.dumps({"extra_info": {"bkchat": {"success": "", "fail": "", event: "group"}}})
            with self.assertRaisesRegex(ValidationError, "BKChat"):
                serializer.validate(dict(attrs, tenant_mode="global", notify_receivers=receivers))
            with self.assertRaisesRegex(ValidationError, "BKChat"):
                gateway.validate_notify_receivers(receivers)
            self.assertEqual(serializer.validate(dict(attrs, notify_receivers=receivers))["tenant_mode"], "single")
        empty = json.dumps({"extra_info": {"bkchat": {"success": "", "fail": ""}}})
        self.assertEqual(gateway.validate_notify_receivers(empty), empty)

    def test_legacy_fixed_group_not_inherited_by_another_tenant(self):
        receivers = {"receiver_group": ["Maintainers"], "extra_info": {"bkchat": {"success": "group"}}}
        for template in (self.legacy, self.local):
            template.notify_receivers = json.dumps(receivers)
            template.ai_notify_group = {"fail": {"chat_id": "group"}}
            template.save()
            task = TaskFlowInstance(project=self.project, template_source="common", template_id=str(template.pk))
            actual = task.get_notify_receivers()
            self.assertEqual(actual["receiver_group"], ["Maintainers"])
            if template == self.legacy:
                self.assertNotIn("bkchat", actual["extra_info"])
                self.assertIsNone(task.get_ai_notify_group())
            else:
                self.assertEqual(actual, receivers)
                self.assertEqual(task.get_ai_notify_group(), template.ai_notify_group)

    def test_shared_notifications_are_local_on_read_export_and_legacy_import(self):
        self.shared.notify_receivers = json.dumps(
            {
                "receiver_group": ["Maintainers", 42, "42"],
                "more_receiver": "old-user",
                "extra_info": {"bkchat": {"success": "old-group"}},
            }
        )
        self.shared.ai_notify_group = {"success": {"web_hook": "https://example.invalid/old-hook"}}
        self.shared.save()
        tenant = self.project.tenant_id
        context = {"request": _make_request({}, tenant_id=tenant)}
        exported = CommonTemplate.objects.export_templates([self.shared.pk], tenant_id=tenant)
        row = exported["template"][self.shared.pk]
        for result in (
            CommonTemplateListSerializer(self.shared, context=context).data,
            CommonTemplateSerializer(self.shared, context=context).data,
            format_template_list_data([self.shared], tenant_id=tenant, include_notify=True),
            format_template_data(self.shared, project=self.project, include_notify=True),
            row,
        ):
            self.assertNotIn("old-group", str(result))
            self.assertNotIn("old-user", str(result))
            self.assertNotIn("old-hook", str(result))
            self.assertIn("Maintainers", str(result))
        self.assertEqual(json.loads(row["notify_receivers"])["receiver_group"], ["Maintainers"])
        # 旧 DAT 仍含完整配置，不能被新租户导入后再次启用。
        row.update(notify_receivers=self.shared.notify_receivers, ai_notify_group=self.shared.ai_notify_group)
        data = json.loads(json.dumps(exported, cls=DjangoJSONEncoder))
        result = CommonTemplate.objects.import_templates(data, False, operator="bob", tenant_id=tenant)
        self.assertTrue(result["result"], result)
        clone = CommonTemplate.objects.get(tenant_id=tenant, pipeline_template__name="shared")
        task = TaskFlowInstance(project=self.project, template_source="common", template_id=str(clone.pk))
        self.assertNotIn("bkchat", task.get_notify_receivers()["extra_info"])
        self.assertFalse(task.get_ai_notify_group())
        self.shared.refresh_from_db()
        owner = CommonTemplateSerializer(self.shared, context={"request": _make_request({}, tenant_id="system")}).data
        self.assertIn("old-group", owner["notify_receivers"])
        self.assertIn("old-hook", str(owner["ai_notify_group"]))

    def make_schedule(self, template, constants=None):
        tree = _dummy_pipeline_tree()
        tree["constants"] = constants or {}
        return PeriodicTask.objects.create(
            name="schedule",
            template=template,
            template_source="common",
            project=self.project,
            cron={},
            creator="bob",
            template_version=template.version,
            pipeline_tree=tree,
        )

    @patch("gcloud.apigw.views.get_periodic_task_list.get_periodic_task_allowed_actions_for_user", return_value={})
    def test_periodic_edit_info_keeps_tasks_with_missing_or_invisible_templates(self, _actions):
        request = _make_request({}, username="bob", tenant_id=self.project.tenant_id)
        request.project = self.project
        request.tz = None
        request.GET = {"include_edit_info": "true"}
        current = self.make_schedule(self.shared)
        outdated = self.make_schedule(self.shared)
        unknown = self.make_schedule(self.shared)
        PeriodicTask.objects.filter(pk=unknown.pk).update(template_version=None)
        deleted = self.make_schedule(self.local)
        hidden = self.make_schedule(self.legacy)
        PeriodicTask.objects.filter(pk=outdated.pk).update(template_version="older")
        self.local.delete()
        CommonTemplate.objects.filter(pk=self.legacy.pk).update(tenant_mode="single", tenant_id="system")

        result = unwrap(get_periodic_task_list)(request, self.project.pk)
        self.assertTrue(result["result"])
        self.assertEqual(
            {row["id"]: row["is_latest"] for row in result["data"]},
            {current.pk: True, outdated.pk: False, unknown.pk: None, deleted.pk: None, hidden.pk: None},
        )
        for task in (deleted, hidden):
            detail = unwrap(get_periodic_task_info)(request, task.pk, self.project.pk)
            self.assertTrue(detail["result"])
            self.assertIsNone(detail["data"]["is_latest"])
            self.assertIsNone(task.template_expired)
        CommonTemplate.objects.filter(pk=self.shared.pk).update(pipeline_template=None)
        self.assertIsNone(unwrap(get_periodic_task_info)(request, current.pk, self.project.pk)["data"]["is_latest"])
        request.GET = {}
        self.assertNotIn("is_latest", unwrap(get_periodic_task_info)(request, deleted.pk, self.project.pk)["data"])

    @patch("gcloud.iam_auth.v4.IAMV4Client")
    @patch.object(Client, "v2_policy_query_by_actions")
    def test_gateway_common_flow_actions_match_writable_scope(self, query, client):
        if not settings.ENABLE_MULTI_TENANT_MODE:
            self.local.tenant_id = self.project.tenant_id = "default"
            self.local.save()
            self.project.save()
        request = _make_request({}, username="bob", tenant_id=self.project.tenant_id)
        request.project = self.project
        request.tz = None
        request.GET = {"template_source": "common"}
        query.return_value = (
            True,
            "",
            [
                {"action": {"id": action}, "condition": {"op": "any", "field": "", "value": ""}}
                for action in COMMON_FLOW_ACTIONS
            ],
        )
        client.return_value.direct_auth_by_resources.return_value = {
            str(t.pk): True for t in (self.local, self.shared, self.legacy)
        }
        client.return_value.direct_auth_by_actions.return_value = {
            "project_view": True,
            "project_common_create_task": True,
            IAMMeta.PROJECT_COMMON_CREATE_PERIODIC_ACTION: True,
        }
        client.return_value.list_authorized_resources.return_value = []
        writes = {"common_flow_edit", "common_flow_delete"}
        for endpoint, args in ((get_common_template_list, ()), (get_template_list, (self.project.pk,))):
            with self.subTest(endpoint=endpoint.__name__):
                result = unwrap(endpoint)(request, *args)
                actions = {row["id"]: set(row["auth_actions"]) for row in result["data"]}
                self.assertEqual(set(actions), {self.local.pk, self.shared.pk, self.legacy.pk})
                self.assertTrue(writes <= actions[self.local.pk])
                self.assertTrue(
                    {"common_flow_view", "common_flow_create_task", "common_flow_create_periodic_task"}
                    <= actions[self.local.pk]
                )
                if endpoint is get_common_template_list and settings.IAM_VERSION == "v3":
                    self.assertIn("common_flow_create", actions[self.shared.pk])
                for template in (self.shared, self.legacy):
                    self.assertEqual(actions[template.pk], actions[self.local.pk] - writes)

    @patch("gcloud.core.apis.drf.viewsets.common_template.get_iam_client")
    def test_web_common_flow_actions_intersect_iam_and_tenant_ownership(self, iam):
        view = CommonFlowViewSet()
        decisions = {
            "common_flow_view": True,
            "common_flow_create_task": True,
            "common_flow_edit": True,
            "common_flow_delete": False,
        }
        iam.return_value.resource_multi_actions_allowed.return_value = decisions
        iam.return_value.batch_resource_multi_actions_allowed.return_value = {
            str(t.pk): decisions for t in (self.local, self.shared, self.legacy)
        }
        for tenant, own in (("tenant-a", self.local), ("system", self.shared)):
            request = _make_request({}, username="bob", tenant_id=tenant)
            templates = [own, self.legacy] if tenant == "system" else [own, self.shared, self.legacy]
            data = view.injection_auth_actions(request, [{"id": t.pk} for t in templates], templates)
            for template, row in zip(templates, data):
                expected = ["common_flow_view", "common_flow_create_task"]
                if tenant == "system" or template == self.local:
                    expected.append("common_flow_edit")
                self.assertCountEqual(row["auth_actions"], expected)
                detail = view.injection_auth_actions(request, {"id": template.pk}, template)
                self.assertCountEqual(detail["auth_actions"], expected)

    def test_periodic_changes_use_saved_business_fields(self):
        hidden = {"source_tag": "job.bk_biz_id", "show_type": "hide", "value": 101, "source_type": "custom"}
        fields = {
            "fixed": hidden,
            "visible": dict(hidden, show_type="show"),
            "ref": dict(hidden, value="${visible}"),
            "other": dict(hidden, source_tag="job.other"),
        }
        changes = {k: 222 for k in fields}
        for template in (self.shared, self.local):
            schedule = self.make_schedule(template, deepcopy(fields))
            schedule.modify_constants(changes)
            saved = PeriodicTask.objects.get(pk=schedule.pk).task.execution_data["constants"]
            expected = dict(changes, fixed=101, ref="${visible}") if template == self.shared else changes
            self.assertEqual({k: f["value"] for k, f in saved.items()}, expected)
        self.assertEqual(changes["fixed"], 222)

    def test_periodic_source_is_checked_before_iam_and_saved_canonically(self):
        tenant = "tenant-a" if settings.ENABLE_MULTI_TENANT_MODE else "default"
        self.project.tenant_id = tenant
        self.project.save()
        request = _make_request({}, username="bob", tenant_id=tenant)
        request.project = self.project
        request.is_trust = False
        for invalid in ("", "unknown", None, [], 1):
            request.body = json.dumps({"template_source": invalid})
            self.assertFalse(CreatePriodicTaskValidator().validate(request)[0])
        self.assertEqual(task_template_source({}), "project")
        for alias in ("business", " project "):
            self.assertEqual(task_template_source({"template_source": alias}), "project")

        key = "${hidden_var}"
        request.body = json.dumps(
            {"template_source": "common ", "name": "task", "constants": {key: "${other}"}, "cron": {"minute": "0"}}
        )
        self.assertTrue(CreatePriodicTaskValidator().validate(request)[0])
        with patch.object(PermissionService, "require_all") as authorize:
            CreatePeriodicTaskInterceptor().process(request, template_id=self.shared.pk, project_id=self.project.pk)
            authorize.assert_called_once()
        tree = _build_two_node_tree()
        tree["constants"][key].update(source_tag="job.bk_biz_id", value=99)
        tree["activities"]["act_1"]["component"]["data"]["hidden_param"]["hook"] = True
        with patch.object(CommonTemplate, "pipeline_tree", new_callable=PropertyMock, return_value=tree), patch(
            "gcloud.apigw.views.create_periodic_task.bk_audit_add_event_on_commit"
        ):
            result = unwrap(create_periodic_task)(request, self.shared.pk, self.project.pk)
        self.assertTrue(result["result"], result)
        schedule = PeriodicTask.objects.get()
        self.assertEqual(schedule.template_source, "common")
        self.assertEqual(schedule.task.execution_data["constants"][key]["value"], 101)
        # 旧网关已保存带空格的来源，修改时仍以原公共流程为准。
        PeriodicTask.objects.filter(pk=schedule.pk).update(template_source="common ")
        PeriodicTask.objects.get(pk=schedule.pk).modify_constants({key: 222})
        self.assertEqual(PeriodicTask.objects.get(pk=schedule.pk).task.execution_data["constants"][key]["value"], 101)

    def test_periodic_rebinding_checks_target_and_original_edit_right(self):
        tenant = "tenant-a" if settings.ENABLE_MULTI_TENANT_MODE else "default"
        self.project.tenant_id = tenant
        self.project.save()
        schedule = self.make_schedule(self.shared)
        request = _make_request(
            {"project": str(self.project.pk), "template_source": "common", "template_id": str(self.shared.pk)},
            username="bob",
            tenant_id=tenant,
        )
        view = SimpleNamespace(action="update")
        permission = PeriodicTaskPermission()
        client = MagicMock()
        service = PermissionService(client)
        with patch.object(permission, "iam_auth_check") as edit, patch(
            "gcloud.core.apis.drf.viewsets.periodic_task.PermissionService", return_value=service
        ) as target:
            self.assertTrue(permission.has_object_permission(request, view, schedule))
            edit.assert_called_once()
            self.assertEqual(edit.call_args.kwargs["action"], IAMMeta.PERIODIC_TASK_EDIT_ACTION)
            target.assert_not_called()
            request.data["template_id"] = self.private.pk
            self.assertFalse(permission.has_object_permission(request, view, schedule))
            request.data["template_id"] = self.legacy.pk
            client.return_value.is_allowed.return_value = False
            client.direct_auth.side_effect = [True, False]
            with self.assertRaises(IAMPermissionDenied):
                permission.has_object_permission(request, view, schedule)
            client.return_value.is_allowed.return_value = True
            client.direct_auth.side_effect = None
            client.direct_auth.return_value = True
            self.assertTrue(permission.has_object_permission(request, view, schedule))
            if settings.IAM_VERSION == "v3":
                pair = client.return_value.is_allowed.call_args.args[0]
                self.assertEqual([r.id for r in pair.resources], [str(self.legacy.pk), str(self.project.pk)])
            else:
                self.assertEqual(
                    [c.args[2] for c in client.direct_auth.call_args_list[-2:]],
                    [IAMMeta.COMMON_FLOW_CREATE_PERIODIC_TASK_ACTION, IAMMeta.PROJECT_COMMON_CREATE_PERIODIC_ACTION],
                )
            request.data.update(template_id=schedule.template_id, project=self.other.pk)
            self.assertFalse(permission.has_object_permission(request, view, schedule))

    def test_periodic_source_change_same_id_keeps_backend_creator_rules(self):
        schedule = self.make_schedule(self.shared)
        TaskTemplate.objects.create(
            pk=self.shared.pk,
            project=self.project,
            pipeline_template=PipelineTemplate.objects.create_model(
                _dummy_pipeline_tree(), name="project", creator="alice"
            ),
        )
        request = _make_request({"project": self.project.pk, "template_id": self.shared.pk})
        permission = PeriodicTaskPermission()
        with patch.object(permission, "iam_auth_check") as check:
            self.assertTrue(permission.has_object_permission(request, SimpleNamespace(action="update"), schedule))
            expected = [IAMMeta.PERIODIC_TASK_EDIT_ACTION]
            if settings.IAM_VERSION == "v3":
                expected.append(IAMMeta.FLOW_CREATE_PERIODIC_TASK_ACTION)
            self.assertEqual([c.kwargs["action"] for c in check.call_args_list], expected)

    def test_periodic_version_filter_skips_missing_common_definition(self):
        current = self.make_schedule(self.shared)
        broken = self.make_schedule(self.local)
        CommonTemplate.objects.filter(pk=self.local.pk).update(pipeline_template=None)
        tasks = PeriodicTask.objects.filter(pk__in=[current.pk, broken.pk])
        for expired, expected in [("false", [current.pk]), ("true", [])]:
            filtered = PeriodicTaskFilter({"template_expired": expired}, queryset=tasks, request=_make_request({}))
            self.assertEqual(list(filtered.qs.values_list("pk", flat=True)), expected)

    def test_missing_definition_skips_only_broken_common_flow_in_history_and_iam(self):
        CommonTemplate.objects.filter(pk=self.local.pk).update(pipeline_template=None)
        ids = [self.shared.pk, self.local.pk]
        self.assertEqual(res_factory.resources_for_common_flow(self.local.pk, "tenant-a"), [])
        for resources in (
            res_factory.resources_list_for_common_flows(ids, "tenant-a"),
            res_factory.resources_list_for_common_flows_project(ids, self.project.pk, "tenant-a"),
        ):
            self.assertEqual([r.id for r, in resources], [str(self.shared.pk)])

        rows = [{"template_id": str(pk), "template_source": "common", "auth_actions": []} for pk in ids]
        with patch("gcloud.iam_auth.utils.backend_class") as backend:
            backend.return_value.common_flow_decisions.return_value = {
                str(self.shared.pk): {IAMMeta.COMMON_FLOW_VIEW_ACTION: True}
            }
            TaskFlowInstanceViewSet._inject_template_related_info(
                _make_request({}), rows, project_id=str(self.project.pk)
            )
            sent = backend.return_value.common_flow_decisions.call_args.args[3]
            self.assertEqual([r.id for r, in sent], [str(self.shared.pk)])
            backend.return_value.common_flow_decisions.reset_mock()
            TaskFlowInstanceViewSet._inject_template_related_info(
                _make_request({}), rows[1:], project_id=str(self.project.pk)
            )
            backend.return_value.common_flow_decisions.assert_not_called()
        self.assertEqual(rows[0]["template_name"], "shared")
        self.assertEqual(rows[0]["auth_actions"], [IAMMeta.COMMON_FLOW_VIEW_ACTION])
        self.assertTrue(rows[1]["template_deleted"])
        self.assertIsNone(rows[1]["template_name"])
        self.assertEqual(rows[1]["auth_actions"], [])

    def test_deleted_common_history_preserves_metadata_without_granting_use(self):
        schedule = self.make_schedule(self.shared)
        rows = []
        for template in (self.local, self.shared, self.private):
            template.notify_type = json.dumps({"success": ["mail"]})
            template.save()
            template.delete()
            rows.append({"template_id": str(template.pk), "template_source": "common", "auth_actions": []})
            task = TaskFlowInstance(project=self.project, template_id=str(template.pk), template_source="common")
            with self.assertRaises(CommonTemplate.DoesNotExist):
                CommonTemplate.objects.usable_by(self.project, template.pk)
            if template == self.private:
                with self.assertRaises(CommonTemplate.DoesNotExist):
                    task.get_notify_type()
            else:
                self.assertEqual(task.get_notify_type()["success"], ["mail"])
        self.assertEqual(schedule.get_notify_type()["success"], ["mail"])
        with patch("gcloud.shortcuts.message.CmsiSender.send") as send, patch(
            "gcloud.periodictask.models.get_business_group_members", return_value=[]
        ):
            send_periodic_task_message(schedule.task, SimpleNamespace(start_at=timezone.now(), ex_data="failed"))
            send.assert_called_once()
        with patch("gcloud.core.apis.drf.viewsets.taskflow.get_flow_allowed_actions_for_user", return_value={}), patch(
            "gcloud.core.apis.drf.viewsets.taskflow.get_common_flow_allowed_actions_for_user_and_project",
            return_value={},
        ):
            TaskFlowInstanceViewSet._inject_template_related_info(
                _make_request({}), rows, project_id=str(self.project.pk)
            )
        self.assertEqual([row["template_name"] for row in rows], ["local", "shared", None])
        self.assertTrue(all(row["template_deleted"] for row in rows))

    def make_parent(self, pk):
        pt = PipelineTemplate.objects.create_model(_dummy_pipeline_tree(), name="private_parent", creator="bob")
        parent = TaskTemplate.objects.create(pk=pk, project=self.project, pipeline_template=pt)
        TemplateRelationship.objects.create(
            ancestor_template_id=pt.template_id,
            descendant_template_id=self.shared.pipeline_template_id,
            subprocess_node_id="node",
            version=self.shared.version,
        )
        return parent

    def test_delete_keeps_other_tenant_references_even_with_identical_ids(self):
        manager = TemplateManager(CommonTemplate)
        for offset in (0, 10):
            parent = self.make_parent(self.shared.pk + offset)
            allowed, message = manager.can_delete(self.shared)
            self.assertFalse(allowed)
            self.assertNotIn(parent.name, message)
            data = manager.batch_delete([self.shared.pk], "system")["data"]
            self.assertEqual(data["fail"], [self.shared.pk])
            for ref in data["references"][self.shared.pk]["template"]:
                self.assertIsNone(ref["id"])
                self.assertNotIn("project_name", ref)
                self.assertNotIn("project_id", ref)
                self.assertNotIn(parent.name, ref["name"])
            self.shared.refresh_from_db()
            self.assertFalse(self.shared.is_deleted)

    @patch("gcloud.template_base.apis.drf.viewsets.template.clear_scope_webhooks")
    @patch("gcloud.template_base.apis.drf.viewsets.template.audit_deleted_templates")
    def test_cleanup_only_for_deleted_project_flows(self, audit, clear):
        parent = self.make_parent(self.shared.pk)
        request = _make_request({}, tenant_id="system")
        request._authorized_batch_delete_template_ids = [self.shared.pk, self.private.pk]
        result = CommonTemplateViewSet().batch_delete(request).data
        self.assertEqual(result["success"], [self.private.pk])
        self.assertEqual(result["fail"], [self.shared.pk])
        clear.assert_not_called()
        request.user.tenant_id = "tenant-a"
        request._authorized_batch_delete_template_ids = [parent.pk]
        clear.return_value = {"result": True}
        self.assertEqual(ProjectTemplateViewSet().batch_delete(request).data["success"], [parent.pk])
        clear.assert_called_once_with([parent.pk])

    def test_blocked_parent_keeps_child_and_hides_foreign_schedule(self):
        TemplateRelationship.objects.create(
            ancestor_template_id=self.shared.pipeline_template_id,
            descendant_template_id=self.legacy.pipeline_template_id,
            subprocess_node_id="child",
            version=self.legacy.version,
        )
        schedule = ClockedTask.objects.create(
            project_id=self.project.pk,
            template_source="common",
            template_id=self.shared.pk,
            task_name="private_schedule",
            plan_start_time=timezone.now(),
        )
        manager = TemplateManager(CommonTemplate)
        ids = [self.shared.pk, self.legacy.pk]
        result = manager.batch_delete(ids, "system")["data"]
        self.assertCountEqual(result["fail"], ids)
        self.assertNotIn(schedule.task_name, str(result))
        ClockedTask.objects.filter(pk=schedule.pk).delete()
        self.assertCountEqual(manager.batch_delete(ids, "system")["data"]["success"], ids)

    @patch("gcloud.template_base.apis.drf.permission.allow_or_raise_auth_failed")
    def test_scheme_authorization_resolves_one_template(self, authorize):
        parent = self.make_parent(self.shared.pk)
        req = _make_request({"template_id": parent.pk}, username="bob")
        req.query_params = {}
        view = TemplateSchemeViewSet()
        view.detail, view.action = False, "batch_operate"
        permission = SchemeEditPermission()
        for extra in ({}, {"template_type": "common"}, {"template_type": "common", "project_id": self.project.pk}):
            req.data = dict(template_id=parent.pk, **extra)
            with self.assertRaises(PermissionDenied):
                permission.has_permission(req, view)
        authorize.assert_not_called()
        req.data = {"template_id": parent.pk, "project_id": self.project.pk}
        self.assertTrue(permission.has_permission(req, view))
        self.assertEqual(req.scheme_template, parent)
        scheme = TemplateScheme.objects.create(
            template=self.shared.pipeline_template, unique_id="test", name="test", data={}
        )
        view.action = "update"
        with self.assertRaises(PermissionDenied):
            permission.has_object_permission(req, view, scheme)
        default = DefaultTemplateScheme.objects.create(template_id=self.shared.pk)
        with self.assertRaises(PermissionDenied):
            permission.has_object_permission(req, view, default)
        local = DefaultTemplateScheme.objects.create(template_id=parent.pk, project_id=self.project.pk)
        defaults = DefaultTemplateSchemeViewSet()
        defaults.request, defaults.detail = req, False
        self.assertEqual(list(defaults.get_queryset()), [local])
        serializer = defaults.serializer_class(
            local, data={"project_id": -1, "template_id": self.local.pk}, partial=True
        )
        serializer.is_valid(raise_exception=True)
        defaults.perform_update(serializer)
        local.refresh_from_db()
        self.assertEqual((local.project_id, local.template_id), (self.project.pk, parent.pk))

    def test_market_uses_active_iam_backend(self):
        tenant = "tenant-a" if settings.ENABLE_MULTI_TENANT_MODE else "default"
        local = self.make("local_creator", tenant, "single")
        req = _make_request({}, tenant_id=tenant)
        req.method = "GET"
        req.user.is_authenticated = True
        req.authenticators = []
        req.query_params = {"template_source": "common", "template_id": local.pk, "project_id": -1}
        client = MagicMock()
        client.return_value.is_allowed.return_value = False
        client.direct_auth.return_value = False
        with override_settings(ENABLE_TEMPLATE_MARKET=True), patch(
            "gcloud.contrib.template_market.permission.PermissionService", return_value=PermissionService(client)
        ):
            view = TemplatePreviewAPIView()
            if settings.IAM_VERSION == "v4":
                view.check_permissions(req)
                self.assertEqual(view.preview_template, local)
            else:
                with self.assertRaises(PermissionDenied):
                    view.check_permissions(req)
            req.query_params["template_id"] = self.shared.pk
            with self.assertRaises(PermissionDenied):
                view.check_permissions(req)

    def test_child_uses_target_business_after_parent_inputs(self):
        tree = _dummy_pipeline_tree()
        tree["activities"]["child"] = {
            "type": "SubProcess",
            "template_source": "common",
            "template_id": self.shared.pipeline_template_id,
            "constants": {
                "biz": {"source_type": "custom", "source_tag": "input.input", "value": 99, "show_type": "show"},
                "text": {"value": "parent", "show_type": "hide"},
                "expired": {"value": 123},
                "output": {"value": 123},
            },
        }
        child_tree = _dummy_pipeline_tree()
        child_tree["constants"] = {
            "biz": {"source_type": "custom", "source_tag": "job.bk_biz_id", "value": 11, "show_type": "hide"},
            "text": {"source_type": "custom", "show_type": "show", "value": "child"},
            "output": {"source_type": "component_outputs", "show_type": "show", "value": 0, "index": 2},
        }
        child_tree["outputs"] = ["biz", "text", "output"]
        with patch.object(CommonTemplate, "get_pipeline_tree_by_version", return_value=child_tree):
            PipelineTemplateWebWrapper.unfold_subprocess(tree, TaskTemplate, project=self.project)
        child = tree["activities"]["child"]["pipeline"]
        self.assertEqual(child["constants"]["biz"]["value"], self.project.bk_biz_id)
        self.assertEqual(child["constants"]["biz"]["source_tag"], "job.bk_biz_id")
        self.assertEqual(child["constants"]["text"]["value"], "parent")
        self.assertEqual(child["constants"]["text"]["show_type"], "show")
        self.assertEqual(child["constants"]["output"]["value"], 0)
        self.assertNotIn("expired", child["constants"])

    @patch("gcloud.contrib.template_market.permission.PermissionService.is_allowed")
    def test_market_checks_switch_visibility_and_iam(self, allowed):
        req = _make_request({}, username="bob")
        req.user.is_authenticated = True
        req.authenticators = []
        req.method = "GET"
        req.query_params = {"template_source": "common", "template_id": self.shared.pk, "project_id": self.project.pk}
        view = TemplatePreviewAPIView()
        with override_settings(ENABLE_TEMPLATE_MARKET=False), self.assertRaises(PermissionDenied):
            view.check_permissions(req)
        with override_settings(ENABLE_TEMPLATE_MARKET=True):
            req.query_params["template_id"] = self.private.pk
            with self.assertRaises(PermissionDenied):
                view.check_permissions(req)
            allowed.assert_not_called()
            req.query_params["template_id"] = self.shared.pk
            allowed.return_value = False
            with self.assertRaises(PermissionDenied):
                view.check_permissions(req)
            self.assertEqual(allowed.call_args.args[2].action_id, IAMMeta.COMMON_FLOW_VIEW_ACTION)
            allowed.return_value = True
            view.check_permissions(req)
            self.assertEqual(view.get(req).data["data"]["name"], self.shared.name)
