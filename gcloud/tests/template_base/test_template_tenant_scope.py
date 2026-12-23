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
from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.test import TestCase, override_settings
from django.utils import timezone
from iam.api.client import Client
from pipeline.models import PipelineTemplate, TemplateRelationship, TemplateScheme
from rest_framework.exceptions import PermissionDenied, ValidationError

from gcloud import err_code
from gcloud.apigw.views.get_common_template_list import get_common_template_list
from gcloud.apigw.views.get_template_list import get_template_list
from gcloud.apigw.views.modify_template_notify import modify_template_notify
from gcloud.clocked_task.models import ClockedTask
from gcloud.clocked_task.tasks import parse_exclude_task_nodes_id_from_params
from gcloud.common_template.apis.django import api as common_api
from gcloud.common_template.models import CommonTemplate
from gcloud.contrib.template_market.viewsets import TemplatePreviewAPIView
from gcloud.core.apis.drf.viewsets.common_template import CommonTemplateViewSet as CommonFlowViewSet
from gcloud.core.models import Project
from gcloud.iam_auth import IAMMeta, PermissionCheck, PermissionService, res_factory
from gcloud.iam_auth.conf import COMMON_FLOW_ACTIONS
from gcloud.iam_auth.exceptions import MultiAuthFailedException
from gcloud.iam_auth.repository import list_creator_local_ids
from gcloud.iam_auth.resource_api_v3 import Provider
from gcloud.iam_auth.resource_api_v4.providers import PROVIDERS
from gcloud.iam_auth.v3 import policy_queryset
from gcloud.periodictask.models import PeriodicTask
from gcloud.tasktmpl3.apis.drf.permissions import BatchTemplateFormWithSchemesPermissions
from gcloud.tasktmpl3.apis.drf.viewsets.batch_form_with_schemes import BatchTemplateFormWithSchemesView
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.template_base.apis.django import api as template_base_api
from gcloud.template_base.apis.drf.permission import SchemeEditPermission
from gcloud.template_base.apis.drf.viewsets.template import CommonTemplateViewSet, ProjectTemplateViewSet
from gcloud.template_base.apis.drf.viewsets.template_scheme import DefaultTemplateSchemeViewSet, TemplateSchemeViewSet
from gcloud.template_base.domains.importer import TemplateImporter
from gcloud.template_base.domains.template_manager import TemplateManager
from gcloud.template_base.models import DefaultTemplateScheme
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
                PipelineTemplateWebWrapper.unfold_subprocess(self.with_child(flow, schemes=ids), TaskTemplate)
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
        PipelineTemplateWebWrapper.unfold_subprocess(tree, TaskTemplate)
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
