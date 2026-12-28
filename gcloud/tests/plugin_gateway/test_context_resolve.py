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

from django.test import TestCase, override_settings

from gcloud.core.models import Project
from gcloud.plugin_gateway.constants import PLUGIN_SOURCE_THIRD_PARTY
from gcloud.plugin_gateway.exceptions import PluginGatewayContextResolveError
from gcloud.plugin_gateway.models import PluginGatewaySourceConfig
from gcloud.plugin_gateway.services.context import PluginGatewayContextService


class PluginGatewayContextResolveTestCase(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="biz2", creator="admin", bk_biz_id=2, from_cmdb=True)
        self.source_config = PluginGatewaySourceConfig.objects.create(
            source_key="bkflow",
            display_name="BKFlow",
            default_project_id=None,
            scope_project_map={"space:88": self.project.id},
        )

    def test_biz_scope_resolves_project_and_operator(self):
        context = {"scope_type": "biz", "scope_value": "2", "operator": "zhangsan", "task_id": "task-001"}

        resolved = PluginGatewayContextService.resolve_run_context(self.source_config, context)

        self.assertEqual(resolved["project_id"], self.project.id)
        self.assertEqual(resolved["bk_biz_id"], 2)
        self.assertEqual(resolved["tenant_id"], self.project.tenant_id)
        self.assertEqual(resolved["operator"], "zhangsan")
        self.assertEqual(resolved["scope_type"], "biz")
        self.assertEqual(resolved["scope_value"], "2")
        self.assertEqual(resolved["task_id"], "task-001")

    def test_bkcc_scope_resolves_project(self):
        context = {"scope_type": "bkcc", "scope_value": "2"}

        resolved = PluginGatewayContextService.resolve_run_context(self.source_config, context)

        self.assertEqual(resolved["project_id"], self.project.id)
        self.assertEqual(resolved["bk_biz_id"], 2)

    @override_settings(PLUGIN_GATEWAY_BIZ_SCOPE_TYPES=("business",))
    def test_configured_biz_scope_type_resolves_project(self):
        context = {"scope_type": "business", "scope_value": "2"}

        resolved = PluginGatewayContextService.resolve_run_context(self.source_config, context)

        self.assertEqual(resolved["project_id"], self.project.id)
        self.assertEqual(resolved["bk_biz_id"], 2)

    @override_settings(PLUGIN_GATEWAY_BIZ_SCOPE_TYPES=("business",))
    def test_configured_biz_scope_types_replace_defaults(self):
        with self.assertRaises(PluginGatewayContextResolveError):
            PluginGatewayContextService.resolve_run_context(
                self.source_config,
                {"scope_type": "biz", "scope_value": "2"},
            )

    def test_mapping_table_resolves_non_biz_scope(self):
        context = {"scope_type": "space", "scope_value": "88", "operator": "lisi"}

        resolved = PluginGatewayContextService.resolve_run_context(self.source_config, context)

        self.assertEqual(resolved["project_id"], self.project.id)
        self.assertEqual(resolved["bk_biz_id"], 2)
        self.assertEqual(resolved["operator"], "lisi")

    def test_default_project_fallback(self):
        self.source_config.default_project_id = self.project.id
        self.source_config.scope_project_map = {}
        self.source_config.save()

        resolved = PluginGatewayContextService.resolve_run_context(self.source_config, None)

        self.assertEqual(resolved["project_id"], self.project.id)
        self.assertEqual(resolved["bk_biz_id"], 2)
        self.assertEqual(resolved["operator"], "")

    def test_unresolved_context_raises(self):
        self.source_config.scope_project_map = {}
        self.source_config.default_project_id = None
        self.source_config.save()

        with self.assertRaises(PluginGatewayContextResolveError):
            PluginGatewayContextService.resolve_run_context(
                self.source_config,
                {"scope_type": "other", "scope_value": "x"},
            )

    def test_missing_mapped_project_raises(self):
        self.source_config.scope_project_map = {"space:404": 404}
        self.source_config.save()

        with self.assertRaises(PluginGatewayContextResolveError):
            PluginGatewayContextService.resolve_run_context(
                self.source_config,
                {"scope_type": "space", "scope_value": "404"},
            )

    @override_settings(BK_SOPS_HOST="https://bksops.example.com/")
    def test_resolve_form_context_reuses_biz_project_resolution(self):
        project = Project.objects.create(name="biz9991", creator="admin", bk_biz_id=9991, from_cmdb=True)

        context = PluginGatewayContextService.resolve_form_context(
            source_config=self.source_config,
            scope_type="biz",
            scope_value="9991",
            plugin_source=PLUGIN_SOURCE_THIRD_PARTY,
            plugin_code="danny-test-plugi",
        )

        self.assertEqual(context["project"]["id"], project.id)
        self.assertEqual(context["project"]["bk_biz_id"], 9991)
        self.assertTrue(context["project"]["from_cmdb"])
        self.assertEqual(context["biz_cc_id"], 9991)
        self.assertEqual(context["site_url"], "https://bksops.example.com/")
        self.assertEqual(context["component"], "https://bksops.example.com/api/v3/component/")
        self.assertEqual(
            context["bk_plugin_api_host"]["danny-test-plugi"],
            "https://bksops.example.com/plugin_service/data_api/danny-test-plugi/",
        )
        self.assertNotIn("operator", context)
        json.dumps(context)

    def test_resolve_form_context_reuses_scope_project_map(self):
        context = PluginGatewayContextService.resolve_form_context(
            source_config=self.source_config,
            scope_type="space",
            scope_value="88",
        )

        self.assertEqual(context["project"]["id"], self.project.id)
        self.assertEqual(context["biz_cc_id"], self.project.bk_biz_id)

    def test_resolve_form_context_reuses_default_project(self):
        self.source_config.scope_project_map = {}
        self.source_config.default_project_id = self.project.id
        self.source_config.save(update_fields=["scope_project_map", "default_project_id"])

        context = PluginGatewayContextService.resolve_form_context(
            source_config=self.source_config,
            scope_type=None,
            scope_value=None,
        )

        self.assertEqual(context["project"]["id"], self.project.id)

    def test_resolve_form_context_raises_when_project_cannot_be_resolved(self):
        self.source_config.scope_project_map = {}
        self.source_config.default_project_id = None
        self.source_config.save(update_fields=["scope_project_map", "default_project_id"])

        with self.assertRaises(PluginGatewayContextResolveError):
            PluginGatewayContextService.resolve_form_context(
                source_config=self.source_config,
                scope_type="space",
                scope_value="missing",
            )

    def test_resolve_run_context_filters_biz_scope_by_tenant(self):
        project_a = Project.objects.create(
            name="biz_shared_a", creator="admin", bk_biz_id=500, from_cmdb=True, tenant_id="tenant-a"
        )
        project_b = Project.objects.create(
            name="biz_shared_b", creator="admin", bk_biz_id=500, from_cmdb=True, tenant_id="tenant-b"
        )

        resolved_a = PluginGatewayContextService.resolve_run_context(
            self.source_config, {"scope_type": "biz", "scope_value": "500"}, tenant_id="tenant-a"
        )
        resolved_b = PluginGatewayContextService.resolve_run_context(
            self.source_config, {"scope_type": "biz", "scope_value": "500"}, tenant_id="tenant-b"
        )

        self.assertEqual(resolved_a["project_id"], project_a.id)
        self.assertEqual(resolved_b["project_id"], project_b.id)

    def test_resolve_run_context_rejects_mismatched_tenant_for_mapped_and_default_project(self):
        self.source_config.default_project_id = self.project.id
        self.source_config.save(update_fields=["default_project_id"])

        with self.assertRaises(PluginGatewayContextResolveError):
            PluginGatewayContextService.resolve_run_context(
                self.source_config, {"scope_type": "space", "scope_value": "88"}, tenant_id="other-tenant"
            )

        with self.assertRaises(PluginGatewayContextResolveError):
            PluginGatewayContextService.resolve_run_context(self.source_config, {}, tenant_id="other-tenant")

    def test_resolve_form_context_enforces_tenant_id(self):
        with self.assertRaises(PluginGatewayContextResolveError):
            PluginGatewayContextService.resolve_form_context(
                source_config=self.source_config,
                scope_type="space",
                scope_value="88",
                tenant_id="other-tenant",
            )
