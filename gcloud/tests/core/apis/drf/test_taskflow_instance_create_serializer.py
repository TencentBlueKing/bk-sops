# -*- coding: utf-8 -*-
"""SOPS-07 回归：创建任务必须以模板树为基准重建执行树，客户端只能改常量值。"""

import json
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

from django.test import SimpleTestCase
from rest_framework import serializers

from gcloud.core.apis.drf.serilaziers.taskflow_instance import CreateTaskFlowInstanceSerializer

PREVIEW_PATH = (
    "gcloud.core.apis.drf.serilaziers.taskflow_instance."
    "PipelineTemplateWebPreviewer.preview_pipeline_tree_exclude_task_nodes"
)


class CreateTaskFlowInstancePipelineTreeRebuildTestCase(SimpleTestCase):
    @staticmethod
    def _template_tree():
        return {
            "activities": {
                "act_safe": {
                    "id": "act_safe",
                    "type": "ServiceActivity",
                    "name": "安全插件",
                    "optional": False,
                    "component": {"code": "sleep_timer", "version": "legacy", "data": {}},
                },
                "act_optional": {
                    "id": "act_optional",
                    "type": "ServiceActivity",
                    "name": "可选节点",
                    "optional": True,
                    "component": {"code": "sleep_timer", "version": "legacy", "data": {}},
                },
            },
            "constants": {"${name}": {"key": "${name}", "value": "template-value"}},
            "line": [],
            "location": [],
            "outputs": [],
            "gateways": {},
            "start_event": {"id": "start_event_1"},
            "end_event": {"id": "end_event_1"},
        }

    def _serializer(self, template_tree):
        serializer = CreateTaskFlowInstanceSerializer()
        serializer._validated_template = SimpleNamespace(
            pipeline_template_id=1,
            get_pipeline_tree_by_version=Mock(return_value=template_tree),
        )
        return serializer

    @patch(PREVIEW_PATH)
    def test_structure_comes_from_template_while_constant_value_is_applied(self, mock_preview):
        template_tree = self._template_tree()
        submitted_tree = json.loads(json.dumps(template_tree))
        submitted_tree["activities"]["act_safe"]["component"]["code"] = "job_fast_execute_script"
        submitted_tree["activities"]["act_safe"]["component"]["data"] = {"script_content": "rm -rf /tmp"}
        submitted_tree["constants"]["${name}"]["value"] = "user-value"
        submitted_tree["activities"].pop("act_optional")

        rebuilt = self._serializer(template_tree)._rebuild_pipeline_tree_from_template(submitted_tree)

        self.assertEqual(rebuilt["activities"]["act_safe"]["component"]["code"], "sleep_timer")
        self.assertEqual(rebuilt["activities"]["act_safe"]["component"]["data"], {})
        self.assertEqual(rebuilt["constants"]["${name}"]["value"], "user-value")
        mock_preview.assert_called_once_with(ANY, ["act_optional"])

    @patch(PREVIEW_PATH)
    def test_template_tree_is_not_mutated_by_constant_values(self, mock_preview):
        template_tree = self._template_tree()
        submitted_tree = json.loads(json.dumps(template_tree))
        submitted_tree["constants"]["${name}"]["value"] = "user-value"

        self._serializer(template_tree)._rebuild_pipeline_tree_from_template(submitted_tree)

        self.assertEqual(template_tree["constants"]["${name}"]["value"], "template-value")

    def test_rejects_activity_not_in_template(self):
        submitted_tree = self._template_tree()
        submitted_tree["activities"]["act_injected"] = {
            "id": "act_injected",
            "type": "ServiceActivity",
            "optional": False,
            "component": {"code": "job_fast_execute_script", "version": "v1", "data": {}},
        }

        with self.assertRaises(serializers.ValidationError):
            self._serializer(self._template_tree())._rebuild_pipeline_tree_from_template(submitted_tree)

    def test_rejects_removed_non_optional_activity(self):
        submitted_tree = self._template_tree()
        submitted_tree["activities"].pop("act_safe")

        with self.assertRaises(serializers.ValidationError):
            self._serializer(self._template_tree())._rebuild_pipeline_tree_from_template(submitted_tree)

    def test_requires_validated_template(self):
        with self.assertRaises(serializers.ValidationError):
            CreateTaskFlowInstanceSerializer()._rebuild_pipeline_tree_from_template(self._template_tree())
