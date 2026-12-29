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
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from pipeline.models import PipelineInstance, PipelineTemplate, Snapshot

from gcloud.core.apis.drf.serilaziers.taskflow_instance import RetrieveTaskFlowInstanceSerializer
from gcloud.core.models import Project
from gcloud.taskflow3.meta import restore_missing_meta
from gcloud.taskflow3.models import TaskFlowInstance

KEY = "${choice}"


class TaskMetaTest(TestCase):
    def setUp(self):
        self.variable = {
            "key": KEY,
            "value": "yes",
            "source_type": "custom",
            "source_tag": "select.select",
            "custom_type": "select",
            "version": "legacy",
            "is_meta": True,
        }
        self.config = {
            "datasource": "0",
            "type": "0",
            "default": "no",
            "items_text": '[{"text":"Yes","value":"yes"},{"text":"No","value":"no"}]',
        }
        self.original = dict(self.variable, value=self.config)
        self.tree = {
            "constants": {KEY: self.variable},
            "activities": {},
            "gateways": {},
            "flows": {"f": {"id": "f", "source": "start", "target": "end"}},
            "start_event": {"id": "start", "type": "EmptyStartEvent", "incoming": "", "outgoing": "f"},
            "end_event": {"id": "end", "type": "EmptyEndEvent", "incoming": ["f"]},
            "outputs": [],
        }
        self.snapshot = Snapshot.objects.create_snapshot(dict(deepcopy(self.tree), constants={KEY: self.original}))
        self.owner = SimpleNamespace(snapshot=self.snapshot)

    def test_creation_persists_meta_and_keeps_input(self):
        template = PipelineTemplate.objects.create(template_id="tpl", snapshot=self.snapshot)
        self.tree["template_version"] = self.snapshot.md5sum
        instance = TaskFlowInstance.objects.create_pipeline_instance(
            SimpleNamespace(id=1, pipeline_template=template),
            pipeline_tree=self.tree,
            name="test",
            creator="tester",
        )
        instance.refresh_from_db()
        self.assertEqual(instance.execution_data["constants"][KEY], dict(self.variable, meta=self.original))

    def test_detail_recovers_without_writing_to_execution_snapshot(self):
        instance = PipelineInstance.objects.create(
            instance_id="test", snapshot=self.snapshot, execution_snapshot=Snapshot.objects.create_snapshot(self.tree)
        )
        task = TaskFlowInstance(pipeline_instance=instance)
        serializer = RetrieveTaskFlowInstanceSerializer()
        for _ in range(2):
            result = json.loads(serializer.get_pipeline_tree(task))
            self.assertEqual(result["constants"][KEY], dict(self.variable, meta=self.original))
            self.assertNotIn("meta", instance.execution_data["constants"][KEY])
        instance.refresh_from_db()
        self.assertNotIn("meta", instance.execution_data["constants"][KEY])

    @patch("gcloud.taskflow3.models.NodeCommandDispatcher.get_outputs")
    def test_gateway_detail_restores_both_constant_views_without_changing_outputs(self, get_outputs):
        self.variable["name"] = "Choice"
        get_outputs.return_value = {"result": True, "data": {KEY: "output"}}
        instance = PipelineInstance.objects.create(
            instance_id="gateway",
            snapshot=self.snapshot,
            execution_snapshot=Snapshot.objects.create_snapshot(self.tree),
        )
        task = TaskFlowInstance(id=1, project=Project(id=1, name="test"), pipeline_instance=instance)
        detail = task.get_task_detail()
        expected = dict(self.variable, meta=self.original)
        self.assertEqual(detail["constants"][KEY], expected)
        self.assertEqual(detail["pipeline_tree"]["constants"][KEY], expected)
        self.assertEqual(detail["outputs"], [{"key": KEY, "name": "Choice", "value": "output"}])
        self.assertNotIn("meta", instance.execution_data["constants"][KEY])
        instance.refresh_from_db()
        self.assertNotIn("meta", instance.execution_data["constants"][KEY])

    def test_existing_meta_and_simplified_variables_do_not_load_snapshot(self):
        for changes in ({"meta": {"value": "custom"}}, {"is_meta": False}, {"value": self.config}):
            tree = {"constants": {KEY: dict(self.variable, **changes)}}
            self.assertIs(restore_missing_meta(tree, object()), tree)

    def test_skip_unavailable_or_incompatible_snapshot(self):
        for owner in (None, SimpleNamespace(snapshot=None)):
            self.assertIs(restore_missing_meta(self.tree, owner), self.tree)
        stale = dict(self.tree, template_version="old")
        self.assertIs(restore_missing_meta(stale, self.owner), stale)
        for changes in (
            {"key": "other"},
            {"version": "new"},
            {"source_tag": "other"},
            {"custom_type": "other"},
            {"is_meta": False},
            {"meta": {}},
            {"value": "no"},
            {"value": dict(self.config, datasource="1")},
            {"value": dict(self.config, items_text="bad")},
            {"value": dict(self.config, items_text="[{}]")},
        ):
            with self.subTest(changes=changes):
                self.snapshot.data["constants"][KEY] = dict(self.original, **changes)
                self.assertIs(restore_missing_meta(self.tree, self.owner), self.tree)

    def test_incomplete_snapshots_leave_task_unchanged(self):
        for data in (None, [], {}, {"constants": ["invalid"]}, {"constants": {}}):
            self.snapshot.data = data
            self.assertIs(restore_missing_meta(self.tree, self.owner), self.tree)

    def test_invalid_config_does_not_block_other_variables(self):
        key = "${other}"
        self.tree["constants"][key] = dict(self.variable, key=key)
        self.snapshot.data["constants"][key] = dict(self.original, key=key, value={"items_text": "bad"})
        result = restore_missing_meta(self.tree, self.owner)
        self.assertEqual(result["constants"][KEY]["meta"], self.original)
        self.assertNotIn("meta", result["constants"][key])

    def test_static_types_copy_only_missing_meta(self):
        for kind, tag, config, value in (
            ("select", "select.select", dict(self.config, type="1"), ["yes", "no"]),
            ("text_value_select", "select.select", self.config, "yes"),
            ("datatable", "datatable.datatable", {"columns_text": '[{"tag_code":"x","type":"input"}]'}, [{"x": 1}]),
        ):
            with self.subTest(kind=kind):
                var = dict(self.variable, source_tag=tag, custom_type=kind, value=value)
                original = dict(var, value=config)
                self.snapshot.data["constants"][KEY] = original
                tree = {"constants": {KEY: dict(var, meta=None), "other": {"value": 1}}}
                before = deepcopy(tree)
                result = restore_missing_meta(tree, self.owner)
                self.assertEqual(result["constants"][KEY], dict(var, meta=original))
                self.assertEqual(result["constants"]["other"], {"value": 1})
                self.assertIs(restore_missing_meta(result, object()), result)
                self.assertIsNot(result["constants"][KEY]["meta"]["value"], config)
                self.assertEqual(tree, before)
