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

from copy import deepcopy
from unittest.mock import Mock

from django.test import SimpleTestCase

from gcloud.tasktmpl3.domains.constants import preview_node_inputs


class SubprocessPreviewTest(SimpleTestCase):
    def setUp(self):
        self.runtime = Mock()
        self.runtime.get_context.return_value = []
        self.runtime.get_compute_variable.return_value.get.side_effect = RuntimeError("missing group")
        self.pipeline = {
            "data": {
                "inputs": {
                    "${group}": {"type": "lazy", "custom_type": "set_group_selector", "value": "missing"},
                    "${source}": {"type": "plain", "value": "used"},
                    "${alias}": {"type": "splice", "value": "${source}"},
                }
            },
            "activities": {
                "sub": {"type": "SubProcess", "params": {"${arg}": {"type": "splice", "value": "${alias}"}}}
            },
        }

    def test_old_snapshot_skips_unrelated_group_and_resolves_transitive_params(self):
        original = deepcopy(self.pipeline)
        self.assertEqual(preview_node_inputs(self.runtime, self.pipeline, "sub"), {"${arg}": "used"})
        self.runtime.get_compute_variable.assert_not_called()
        self.assertEqual(self.pipeline, original)

    def test_nested_node_only_renders_params_on_its_path(self):
        child = deepcopy(self.pipeline)
        child["activities"]["next"] = child["activities"].pop("sub")
        child["activities"]["next"]["params"]["${arg}"]["value"] = "${arg}"
        self.pipeline["activities"]["sub"]["pipeline"] = child
        result = preview_node_inputs(self.runtime, self.pipeline, "next", subprocess_stack=["sub"])
        self.assertEqual(result, {"${arg}": "used"})
        self.runtime.get_compute_variable.assert_not_called()

    def test_referenced_group_still_reports_failure(self):
        self.pipeline["data"]["inputs"]["${alias}"]["value"] = "${group}"
        with self.assertRaisesRegex(RuntimeError, "missing group"):
            preview_node_inputs(self.runtime, self.pipeline, "sub")

    def test_nested_service_uses_runtime_value_before_lazy_default(self):
        self.runtime.get_context.return_value = [Mock(key="${arg}", value="actual")]
        self.pipeline["activities"]["sub"]["pipeline"] = {
            "data": {"inputs": {"${arg}": self.pipeline["data"]["inputs"]["${group}"]}},
            "activities": {
                "task": {
                    "type": "ServiceActivity",
                    "component": {"code": "echo", "inputs": {"text": {"value": "${arg}"}}},
                }
            },
        }
        result = preview_node_inputs(self.runtime, self.pipeline, "task", subprocess_stack=["sub"])
        self.assertEqual(result, {"text": "actual"})
        self.runtime.get_compute_variable.assert_not_called()

    def test_independent_subprocess_simple_inputs(self):
        constants = {"${arg}": {"value": "${source}"}}
        self.pipeline["data"]["inputs"].pop("${group}")
        self.pipeline["activities"]["task"] = {
            "type": "ServiceActivity",
            "component": {
                "code": "subprocess_plugin",
                "inputs": {"subprocess": {"value": {"pipeline": {"constants": constants}}}},
            },
        }
        result = preview_node_inputs(self.runtime, self.pipeline, "task", subprocess_simple_inputs=True)
        self.assertEqual(result, {"${arg}": "used"})

    def test_literal_subprocess_params_do_not_evaluate_parent_variables(self):
        params = {
            "${ip_group}": {"type": "lazy", "value": {"selectors": ["group"], "group": [{"id": "host-group"}]}},
            "${text}": {"type": "splice", "value": "literal"},
        }
        self.pipeline["activities"]["sub"]["params"] = params
        result = preview_node_inputs(self.runtime, self.pipeline, "sub")
        self.assertEqual(result, {key: info["value"] for key, info in params.items()})
        self.runtime.get_compute_variable.assert_not_called()
