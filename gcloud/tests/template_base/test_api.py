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
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from gcloud.template_base.apis.django.api import _validate_common_flow_subprocess_tenant_mode


class ValidateCommonFlowSubprocessTenantModeTestCase(SimpleTestCase):
    @staticmethod
    def _yaml_docs(child_template_id="child_template"):
        """构造一个父流程（引用子流程）+ 一个子流程的 YAML 文档列表。"""
        return [
            {
                "schema_version": "v1",
                "meta": {"name": "父流程", "id": "parent_template"},
                "spec": {
                    "nodes": [
                        {"type": "EmptyStartEvent", "id": "p_start"},
                        {"type": "SubProcess", "id": "p_sub", "name": "子流程", "template_id": child_template_id},
                        {"type": "EmptyEndEvent", "id": "p_end"},
                    ]
                },
            },
            {
                "schema_version": "v1",
                "meta": {"name": "子流程", "id": "child_template"},
                "spec": {
                    "nodes": [
                        {"type": "EmptyStartEvent", "id": "c_start"},
                        {"type": "EmptyEndEvent", "id": "c_end"},
                    ]
                },
            },
        ]

    def test_global_parent_with_global_child_is_valid(self):
        tenant_modes = {"parent_template": "global", "child_template": "global"}
        is_valid, message = _validate_common_flow_subprocess_tenant_mode(self._yaml_docs(), {}, {}, tenant_modes)
        self.assertTrue(is_valid)
        self.assertEqual(message, "")

    def test_single_parent_with_global_child_is_valid(self):
        # single 父流程不限制子流程，子流程可以是 global
        tenant_modes = {"parent_template": "single", "child_template": "global"}
        is_valid, _ = _validate_common_flow_subprocess_tenant_mode(self._yaml_docs(), {}, {}, tenant_modes)
        self.assertTrue(is_valid)

    def test_single_parent_with_single_child_is_valid(self):
        tenant_modes = {"parent_template": "single", "child_template": "single"}
        is_valid, _ = _validate_common_flow_subprocess_tenant_mode(self._yaml_docs(), {}, {}, tenant_modes)
        self.assertTrue(is_valid)

    def test_global_parent_with_single_child_is_invalid(self):
        tenant_modes = {"parent_template": "global", "child_template": "single"}
        is_valid, message = _validate_common_flow_subprocess_tenant_mode(self._yaml_docs(), {}, {}, tenant_modes)
        self.assertFalse(is_valid)
        self.assertTrue(message)

    @patch("gcloud.template_base.apis.django.api.CommonTemplate.objects.filter")
    def test_global_parent_with_overridden_single_child_is_invalid(self, filter_mock):
        filter_mock.return_value = [SimpleNamespace(id=201, tenant_mode="single")]
        tenant_modes = {"parent_template": "global"}
        override_mappings = {"child_template": 201}
        is_valid, message = _validate_common_flow_subprocess_tenant_mode(
            self._yaml_docs(), override_mappings, {}, tenant_modes
        )
        self.assertFalse(is_valid)
        self.assertTrue(message)

    @patch("gcloud.template_base.apis.django.api.CommonTemplate.objects.filter")
    def test_global_parent_with_overridden_global_child_is_valid(self, filter_mock):
        filter_mock.return_value = [SimpleNamespace(id=201, tenant_mode="global")]
        tenant_modes = {"parent_template": "global"}
        override_mappings = {"child_template": 201}
        is_valid, _ = _validate_common_flow_subprocess_tenant_mode(
            self._yaml_docs(), override_mappings, {}, tenant_modes
        )
        self.assertTrue(is_valid)

    @patch("gcloud.template_base.apis.django.api.CommonTemplate.objects.filter")
    def test_global_parent_with_refer_single_child_is_invalid(self, filter_mock):
        filter_mock.return_value = [SimpleNamespace(id=301, tenant_mode="single")]
        tenant_modes = {"parent_template": "global"}
        refer_mappings = {"child_template": {"template_id": 301, "template_type": "common"}}
        is_valid, message = _validate_common_flow_subprocess_tenant_mode(
            self._yaml_docs(), {}, refer_mappings, tenant_modes
        )
        self.assertFalse(is_valid)
        self.assertTrue(message)

    def test_global_parent_with_external_child_is_skipped(self):
        # 子流程不在 YAML 内（外部引用），不参与租户模式校验，交由 import 阶段的子流程替换逻辑处理
        yaml_docs = [
            {
                "schema_version": "v1",
                "meta": {"name": "父流程", "id": "parent_template"},
                "spec": {
                    "nodes": [
                        {"type": "EmptyStartEvent", "id": "p_start"},
                        {"type": "SubProcess", "id": "p_sub", "name": "子流程", "template_id": "external_child"},
                        {"type": "EmptyEndEvent", "id": "p_end"},
                    ]
                },
            }
        ]
        tenant_modes = {"parent_template": "global"}
        is_valid, _ = _validate_common_flow_subprocess_tenant_mode(yaml_docs, {}, {}, tenant_modes)
        self.assertTrue(is_valid)
