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

import copy
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import RequestFactory, SimpleTestCase, TestCase
from pipeline.core.data.base import DataObject
from pipeline.exceptions import PipelineException
from pipeline.models import PipelineTemplate, Snapshot
from rest_framework import serializers
from rest_framework.exceptions import APIException

from gcloud import err_code
from gcloud.apigw.views.create_task import create_task
from gcloud.apigw.views.fast_create_task import fast_create_task
from gcloud.core.apis.drf.serilaziers.task_template import CreateTaskTemplateSerializer
from gcloud.core.apis.drf.serilaziers.taskflow_instance import CreateTaskFlowInstanceSerializer
from gcloud.core.apis.drf.viewsets.periodic_task import PeriodicTaskViewSet
from gcloud.core.models import Project, ProjectConfig
from gcloud.taskflow3.utils import validate_executor_proxy
from gcloud.tasktmpl3.apis.django.api import generate_process_with_agent
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.template_base.domains.template_manager import TemplateManager
from pipeline_plugins.base.core import BasePluginService
from pipeline_plugins.base.utils import get_task_biz_cc_id
from pipeline_plugins.components.collections.sites.open.job.all_biz_fast_execute_script.v1_0 import (
    AllBizJobFastExecuteScriptComponent,
)
from pipeline_web.parser.format import format_web_data_to_pipeline


def _build_two_node_tree(
    act1_code="sleep_timer",
    act2_code="sleep_timer",
    act1_optional=False,
    act2_optional=True,
    act1_proxy="",
    act2_proxy="",
):
    return {
        "id": "root_1",
        "start_event": {"id": "start_1", "type": "EmptyStartEvent", "incoming": "", "outgoing": "flow_1", "name": ""},
        "end_event": {"id": "end_1", "type": "EmptyEndEvent", "incoming": "flow_3", "outgoing": "", "name": ""},
        "activities": {
            "act_1": {
                "id": "act_1",
                "type": "ServiceActivity",
                "name": "node_1",
                "incoming": "flow_1",
                "outgoing": "flow_2",
                "optional": act1_optional,
                "error_ignorable": False,
                "skippable": True,
                "retryable": True,
                "executor_proxy": act1_proxy,
                "component": {
                    "code": act1_code,
                    "version": "legacy",
                    "data": {
                        "bk_timing": {"hook": False, "value": "${visible_var}"},
                        "hidden_param": {"hook": False, "value": "${hidden_var}"},
                    },
                },
            },
            "act_2": {
                "id": "act_2",
                "type": "ServiceActivity",
                "name": "node_2",
                "incoming": "flow_2",
                "outgoing": "flow_3",
                "optional": act2_optional,
                "error_ignorable": False,
                "skippable": True,
                "retryable": True,
                "executor_proxy": act2_proxy,
                "component": {
                    "code": act2_code,
                    "version": "legacy",
                    "data": {
                        "bk_timing": {"hook": False, "value": "5"},
                    },
                },
            },
        },
        "gateways": {},
        "flows": {
            "flow_1": {"id": "flow_1", "source": "start_1", "target": "act_1", "is_default": False},
            "flow_2": {"id": "flow_2", "source": "act_1", "target": "act_2", "is_default": False},
            "flow_3": {"id": "flow_3", "source": "act_2", "target": "end_1", "is_default": False},
        },
        "constants": {
            "${visible_var}": {
                "key": "${visible_var}",
                "name": "visible",
                "value": "default_visible",
                "show_type": "show",
                "source_type": "custom",
                "source_tag": "input.input",
                "custom_type": "input",
                "source_info": {},
                "index": 0,
                "is_meta": False,
            },
            "${hidden_var}": {
                "key": "${hidden_var}",
                "name": "hidden",
                "value": "default_hidden",
                "show_type": "hide",
                "source_type": "custom",
                "source_tag": "input.input",
                "custom_type": "input",
                "source_info": {},
                "index": 1,
                "is_meta": False,
            },
        },
        "outputs": [],
        "location": [
            {"id": "start_1", "type": "startpoint", "x": 0, "y": 0},
            {"id": "act_1", "type": "tasknode", "x": 100, "y": 0},
            {"id": "act_2", "type": "tasknode", "x": 200, "y": 0},
            {"id": "end_1", "type": "endpoint", "x": 300, "y": 0},
        ],
        "line": [
            {"id": "flow_1", "source": {"id": "start_1"}, "target": {"id": "act_1"}},
            {"id": "flow_2", "source": {"id": "act_1"}, "target": {"id": "act_2"}},
            {"id": "flow_3", "source": {"id": "act_2"}, "target": {"id": "end_1"}},
        ],
    }


class ValidateExecutorProxyTestCase(SimpleTestCase):
    def test_allows_empty_or_self_executor_proxy(self):
        tree = _build_two_node_tree(act1_proxy="", act2_proxy="alice")
        validate_executor_proxy(tree, "alice")

    def test_rejects_reserved_key_in_component_data_or_inputs(self):
        tree = _build_two_node_tree()
        tree["activities"]["act_1"]["component"]["data"]["__executor_proxy"] = {"hook": False, "value": "admin"}
        with self.assertRaises(PipelineException):
            validate_executor_proxy(tree, "alice")

        tree_inputs = _build_two_node_tree()
        tree_inputs["activities"]["act_1"]["component"]["inputs"] = {
            "__executor_proxy": {"type": "plain", "value": "admin"}
        }
        with self.assertRaises(PipelineException):
            validate_executor_proxy(tree_inputs, "alice")

    def test_rejects_mismatched_executor_proxy_without_template(self):
        tree = _build_two_node_tree(act1_proxy="bob")
        with self.assertRaises(PipelineException):
            validate_executor_proxy(tree, "alice")

    def test_allows_matching_template_proxy_when_component_unchanged(self):
        template_tree = _build_two_node_tree(act1_code="sleep_timer", act1_proxy="bob")
        submitted_tree = copy.deepcopy(template_tree)
        validate_executor_proxy(submitted_tree, "alice", template_pipeline_tree=template_tree)

    def test_rejects_matching_template_proxy_when_component_code_changed(self):
        template_tree = _build_two_node_tree(act1_code="sleep_timer", act1_proxy="bob")
        submitted_tree = _build_two_node_tree(act1_code="job_fast_execute_script", act1_proxy="bob")
        with self.assertRaises(PipelineException):
            validate_executor_proxy(submitted_tree, "alice", template_pipeline_tree=template_tree)

    def test_validates_nested_subprocess_recursively(self):
        sub_tree = _build_two_node_tree(act1_proxy="bob")
        parent_tree = _build_two_node_tree()
        parent_tree["activities"]["sub_1"] = {
            "id": "sub_1",
            "type": "SubProcess",
            "pipeline": sub_tree,
        }
        with self.assertRaises(PipelineException):
            validate_executor_proxy(parent_tree, "alice")

        # Matches template nested subprocess
        validate_executor_proxy(copy.deepcopy(parent_tree), "alice", template_pipeline_tree=parent_tree)


class CreateTaskFlowInstanceSerializerTreeBindingTestCase(SimpleTestCase):
    def _make_template(self, tree, project_id=10, template_id=20, pipeline_template_id="pt_1"):
        return SimpleNamespace(
            id=template_id,
            project_id=project_id,
            pipeline_template_id=pipeline_template_id,
            get_pipeline_tree_by_version=lambda version=None: copy.deepcopy(tree),
        )

    def _make_serializer(self, username="alice", tenant_id="t1"):
        request = SimpleNamespace(user=SimpleNamespace(username=username, tenant_id=tenant_id))
        return CreateTaskFlowInstanceSerializer(context={"request": request})

    def test_rebuilds_tree_from_template_and_applies_only_shown_constants(self):
        template_tree = _build_two_node_tree(act1_proxy="bob")
        submitted_tree = copy.deepcopy(template_tree)
        # Modify submitted activity data and constants
        submitted_tree["activities"]["act_1"]["component"]["code"] = "sleep_timer"
        submitted_tree["activities"]["act_1"]["component"]["data"]["bk_timing"]["value"] = "999"
        submitted_tree["constants"]["${visible_var}"]["value"] = "user_value"
        submitted_tree["constants"]["${hidden_var}"]["value"] = "changed_hidden"
        submitted_tree["constants"]["${extra_var}"] = {
            "key": "${extra_var}",
            "value": "extra",
            "show_type": "show",
        }

        template = self._make_template(template_tree)
        serializer = self._make_serializer(username="alice")
        attrs = {
            "template_source": "project",
            "project": SimpleNamespace(id=10),
            "template": template,
            "creator": "alice",
            "pipeline_tree": submitted_tree,
        }

        validated = serializer.validate(attrs)
        rebuilt = validated["pipeline_tree"]
        # Activity component data remains from template
        self.assertEqual(rebuilt["activities"]["act_1"]["component"]["data"]["bk_timing"]["value"], "${visible_var}")
        self.assertEqual(rebuilt["activities"]["act_1"]["executor_proxy"], "bob")
        # Shown constant updated, hidden constant preserved, extra constant dropped
        self.assertEqual(rebuilt["constants"]["${visible_var}"]["value"], "user_value")
        self.assertEqual(rebuilt["constants"]["${hidden_var}"]["value"], "default_hidden")
        self.assertNotIn("${extra_var}", rebuilt["constants"])

    def test_full_template_prunes_unused_group_and_preserves_indirect_inputs(self):
        tree = _build_two_node_tree()
        constants = tree["constants"]
        constants["${set_group}"] = dict(
            constants["${visible_var}"], key="${set_group}", index=2, custom_type="set_group_selector", value="missing"
        )
        constants["${source}"] = dict(constants["${visible_var}"], key="${source}", index=3, value="used")
        submitted = copy.deepcopy(tree)
        submitted["constants"]["${visible_var}"]["value"] = "${source}"
        submitted["constants"].pop("${set_group}")
        rebuilt = self._make_serializer()._build_pipeline_tree_from_template(
            self._make_template(tree), submitted, "alice"
        )
        self.assertEqual(set(rebuilt["constants"]), {"${visible_var}", "${hidden_var}", "${source}"})
        self.assertEqual(set(rebuilt["activities"]), set(tree["activities"]))
        self.assertIn("${set_group}", tree["constants"])

    def test_allows_excluding_optional_node_and_rejects_excluding_required_node(self):
        template_tree = _build_two_node_tree(act1_optional=False, act2_optional=True)
        template = self._make_template(template_tree)
        serializer = self._make_serializer()

        # Excluding optional act_2 succeeds
        submitted_exclude_opt = copy.deepcopy(template_tree)
        submitted_exclude_opt["activities"].pop("act_2")
        attrs = {
            "template_source": "project",
            "project": SimpleNamespace(id=10),
            "template": template,
            "creator": "alice",
            "pipeline_tree": submitted_exclude_opt,
        }
        validated = serializer.validate(attrs)
        self.assertEqual(list(validated["pipeline_tree"]["activities"].keys()), ["act_1"])

        # Excluding non-optional act_1 fails
        submitted_exclude_req = copy.deepcopy(template_tree)
        submitted_exclude_req["activities"].pop("act_1")
        attrs["pipeline_tree"] = submitted_exclude_req
        with self.assertRaises(serializers.ValidationError):
            serializer.validate(attrs)

    def test_rejects_extra_activity_not_in_template(self):
        template_tree = _build_two_node_tree()
        submitted_tree = copy.deepcopy(template_tree)
        submitted_tree["activities"]["act_extra"] = copy.deepcopy(submitted_tree["activities"]["act_2"])
        submitted_tree["activities"]["act_extra"]["id"] = "act_extra"

        template = self._make_template(template_tree)
        serializer = self._make_serializer()
        attrs = {
            "template_source": "project",
            "project": SimpleNamespace(id=10),
            "template": template,
            "creator": "alice",
            "pipeline_tree": submitted_tree,
        }
        with self.assertRaises(serializers.ValidationError):
            serializer.validate(attrs)

    def test_rejects_missing_pipeline_template_id_or_empty_activities(self):
        serializer = self._make_serializer()
        template_missing_pt = self._make_template(_build_two_node_tree(), pipeline_template_id=None)
        attrs = {
            "template_source": "project",
            "project": SimpleNamespace(id=10),
            "template": template_missing_pt,
            "creator": "alice",
            "pipeline_tree": _build_two_node_tree(),
        }
        with self.assertRaises(serializers.ValidationError):
            serializer.validate(attrs)

        with self.assertRaises(serializers.ValidationError):
            serializer.validate_pipeline_tree(json.dumps({"activities": {}}))

    def test_rejects_project_template_from_different_project(self):
        template = self._make_template(_build_two_node_tree(), project_id=99)
        serializer = self._make_serializer()
        attrs = {
            "template_source": "project",
            "project": SimpleNamespace(id=10),
            "template": template,
            "creator": "alice",
            "pipeline_tree": _build_two_node_tree(),
        }
        with self.assertRaises(serializers.ValidationError):
            serializer.validate(attrs)

    def test_rejects_invalid_executor_proxy_in_submitted_tree(self):
        template_tree = _build_two_node_tree(act1_proxy="")
        submitted_tree = _build_two_node_tree(act1_proxy="other_user")
        template = self._make_template(template_tree)
        serializer = self._make_serializer(username="alice")
        attrs = {
            "template_source": "project",
            "project": SimpleNamespace(id=10),
            "template": template,
            "creator": "alice",
            "pipeline_tree": submitted_tree,
        }
        with self.assertRaises(serializers.ValidationError):
            serializer.validate(attrs)

    def test_handles_meta_constants_for_shown_and_hidden_variables(self):
        template_tree = _build_two_node_tree()
        template_tree["constants"]["${visible_var}"].update(
            {
                "is_meta": True,
                "value": {"default": "opt_default", "items_text": "opt_default\nopt_user"},
            }
        )
        template_tree["constants"]["${hidden_var}"].update(
            {
                "is_meta": True,
                "value": {"default": "hidden_default", "items_text": "hidden_default\nhidden_other"},
            }
        )
        submitted_tree = copy.deepcopy(template_tree)
        submitted_tree["constants"]["${visible_var}"]["value"] = "opt_user"
        submitted_tree["constants"]["${hidden_var}"]["value"] = "hidden_other"

        template = self._make_template(template_tree)
        serializer = self._make_serializer()
        attrs = {
            "template_source": "project",
            "project": SimpleNamespace(id=10),
            "template": template,
            "creator": "alice",
            "pipeline_tree": submitted_tree,
        }
        validated = serializer.validate(attrs)
        rebuilt_consts = validated["pipeline_tree"]["constants"]
        self.assertIn("meta", rebuilt_consts["${visible_var}"])
        self.assertEqual(rebuilt_consts["${visible_var}"]["value"], "opt_user")
        self.assertIn("meta", rebuilt_consts["${hidden_var}"])
        self.assertEqual(rebuilt_consts["${hidden_var}"]["value"], "hidden_default")


class CreateTaskFlowInstanceSerializerTemplateLookupTestCase(TestCase):
    def setUp(self):
        self.project_a = Project.objects.create(name="proj-a", creator="alice", bk_biz_id=601, tenant_id="t1")
        self.project_b = Project.objects.create(name="proj-b", creator="alice", bk_biz_id=602, tenant_id="t1")
        self.project_other_tenant = Project.objects.create(name="proj-c", creator="bob", bk_biz_id=603, tenant_id="t2")
        snapshot = Snapshot.objects.create_snapshot(_build_two_node_tree())
        self.pt_a = PipelineTemplate.objects.create(template_id="pt_a", creator="alice", snapshot=snapshot)
        self.template_a = TaskTemplate.objects.create(project=self.project_a, pipeline_template=self.pt_a)
        self.template_no_pt = TaskTemplate.objects.create(project=self.project_a, pipeline_template=None)

    def test_validate_template_enforces_tenant_and_project_and_saves_validated_template(self):
        req_t1 = SimpleNamespace(user=SimpleNamespace(username="alice", tenant_id="t1"))
        serializer = CreateTaskFlowInstanceSerializer(
            data={"template_source": "project", "project": self.project_a.id},
            context={"request": req_t1},
        )
        result = serializer.validate_template(self.template_a.id)
        self.assertEqual(result.id, self.template_a.id)
        self.assertEqual(serializer._validated_template.id, self.template_a.id)

        # Cross-project template rejected
        serializer_other_proj = CreateTaskFlowInstanceSerializer(
            data={"template_source": "project", "project": self.project_b.id},
            context={"request": req_t1},
        )
        with self.assertRaises(serializers.ValidationError):
            serializer_other_proj.validate_template(self.template_a.id)

        # Cross-tenant template rejected
        req_t2 = SimpleNamespace(user=SimpleNamespace(username="bob", tenant_id="t2"))
        serializer_other_tenant = CreateTaskFlowInstanceSerializer(
            data={"template_source": "project", "project": self.project_a.id},
            context={"request": req_t2},
        )
        with self.assertRaises(serializers.ValidationError):
            serializer_other_tenant.validate_template(self.template_a.id)

        # Missing pipeline_template_id rejected cleanly
        with self.assertRaises(serializers.ValidationError):
            serializer.validate_template(self.template_no_pt.id)


class FormatWebDataExecutorProxyTestCase(SimpleTestCase):
    def test_format_strips_component_data_reserved_proxy_when_top_level_empty(self):
        tree = _build_two_node_tree(act1_proxy="")
        tree["activities"]["act_1"]["component"]["data"]["__executor_proxy"] = {
            "hook": False,
            "value": "other_user",
        }
        formatted = format_web_data_to_pipeline(tree)
        self.assertNotIn("__executor_proxy", formatted["activities"]["act_1"]["component"]["inputs"])

    def test_format_uses_top_level_executor_proxy_only(self):
        tree = _build_two_node_tree(act1_proxy="alice")
        tree["activities"]["act_1"]["component"]["data"]["__executor_proxy"] = {
            "hook": False,
            "value": "other_user",
        }
        formatted = format_web_data_to_pipeline(tree)
        proxy_input = formatted["activities"]["act_1"]["component"]["inputs"]["__executor_proxy"]
        self.assertEqual(proxy_input["value"], "alice")
        self.assertFalse(proxy_input["need_render"])


class TemplateAndEntrypointExecutorProxyTestCase(SimpleTestCase):
    def test_task_template_serializer_validates_executor_proxy_on_create_and_update(self):
        request = SimpleNamespace(user=SimpleNamespace(username="alice", tenant_id="t1"))
        create_serializer = CreateTaskTemplateSerializer(context={"request": request})
        bad_tree = _build_two_node_tree(act1_proxy="bob")
        with self.assertRaises(serializers.ValidationError):
            create_serializer.validate(
                {"pipeline_tree": json.dumps(bad_tree), "project": SimpleNamespace(id=1, tenant_id="t1")}
            )

        existing_tree = _build_two_node_tree(act1_code="sleep_timer", act1_proxy="bob")
        existing_template = SimpleNamespace(project_id=1, pipeline_template_id="pt_1", pipeline_tree=existing_tree)
        update_serializer = CreateTaskTemplateSerializer(instance=existing_template, context={"request": request})
        attrs = {
            "pipeline_tree": json.dumps(copy.deepcopy(existing_tree)),
            "project": SimpleNamespace(id=1, tenant_id="t1"),
        }
        self.assertEqual(update_serializer.validate(attrs), attrs)

        swapped_tree = _build_two_node_tree(act1_code="job_fast_execute_script", act1_proxy="bob")
        with self.assertRaises(serializers.ValidationError):
            update_serializer.validate(
                {"pipeline_tree": json.dumps(swapped_tree), "project": SimpleNamespace(id=1, tenant_id="t1")}
            )

    def test_template_manager_create_and_update_validate_executor_proxy(self):
        manager = TemplateManager(template_model_cls=TaskTemplate)
        bad_tree = _build_two_node_tree(act1_proxy="bob")
        with patch("gcloud.template_base.domains.template_manager.validate_web_pipeline_tree"):
            result = manager.create_pipeline(name="tmpl", creator="alice", pipeline_tree=bad_tree)
        self.assertFalse(result["result"])

        old_tree = _build_two_node_tree(act1_code="sleep_timer", act1_proxy="bob")
        pipeline_template = MagicMock()
        pipeline_template.data = copy.deepcopy(old_tree)

        swapped_tree = _build_two_node_tree(act1_code="job_fast_execute_script", act1_proxy="bob")
        with patch("gcloud.template_base.domains.template_manager.validate_web_pipeline_tree"):
            result = manager.update_pipeline(
                pipeline_template=pipeline_template, editor="alice", pipeline_tree=swapped_tree
            )
        self.assertFalse(result["result"])

        unchanged_tree = copy.deepcopy(old_tree)
        with patch("gcloud.template_base.domains.template_manager.validate_web_pipeline_tree"), patch(
            "gcloud.template_base.domains.template_manager.replace_template_id"
        ), patch("gcloud.template_base.domains.template_manager.NodeInTemplate.objects.update_nodes_in_template"):
            result = manager.update_pipeline(
                pipeline_template=pipeline_template, editor="alice", pipeline_tree=unchanged_tree
            )
        self.assertTrue(result["result"])

    def test_periodic_task_handle_serializer_validates_executor_proxy(self):
        template_tree = _build_two_node_tree(act1_proxy="bob")
        template = SimpleNamespace(pipeline_template_id="pt1", pipeline_tree=template_tree, version="v1")
        request = SimpleNamespace(user=SimpleNamespace(username="alice", tenant_id="t1"))

        bad_tree = _build_two_node_tree(act1_proxy="charlie")
        serializer = SimpleNamespace(
            instance=None,
            validated_data={
                "template_source": "project",
                "template_id": 1,
                "project": SimpleNamespace(id=10),
                "pipeline_tree": bad_tree,
                "name": "ptask",
            },
        )
        with patch(
            "gcloud.core.apis.drf.viewsets.periodic_task.TaskTemplate.objects.filter",
            return_value=SimpleNamespace(first=lambda: template),
        ), patch("gcloud.core.apis.drf.viewsets.periodic_task.replace_template_id"), patch(
            "gcloud.core.apis.drf.viewsets.periodic_task.validate_web_pipeline_tree"
        ):
            with self.assertRaises(APIException):
                PeriodicTaskViewSet._handle_serializer(request, serializer)

        # Component modification on non-proxy node is discarded; visible constant update is applied
        modified_tree = copy.deepcopy(template_tree)
        modified_tree["activities"]["act_2"]["component"]["code"] = "other_plugin"
        modified_tree["activities"]["act_2"]["component"]["data"]["bk_timing"]["value"] = "999"
        modified_tree["constants"]["${visible_var}"]["value"] = "new_val"
        modified_tree["constants"]["${hidden_var}"]["value"] = "changed_hidden"
        serializer.validated_data["pipeline_tree"] = modified_tree
        with patch(
            "gcloud.core.apis.drf.viewsets.periodic_task.TaskTemplate.objects.filter",
            return_value=SimpleNamespace(first=lambda: template),
        ), patch("gcloud.core.apis.drf.viewsets.periodic_task.replace_template_id"), patch(
            "gcloud.core.apis.drf.viewsets.periodic_task.validate_web_pipeline_tree"
        ):
            result = PeriodicTaskViewSet._handle_serializer(request, serializer)
        self.assertEqual(result.validated_data["template"], template)
        rebuilt = result.validated_data["pipeline_tree"]
        self.assertEqual(rebuilt["activities"]["act_2"]["component"]["code"], "sleep_timer")
        self.assertEqual(rebuilt["activities"]["act_2"]["component"]["data"]["bk_timing"]["value"], "5")
        self.assertEqual(rebuilt["constants"]["${visible_var}"]["value"], "new_val")
        self.assertEqual(rebuilt["constants"]["${hidden_var}"]["value"], "default_hidden")

        # Extra activity not in template is rejected
        extra_tree = copy.deepcopy(template_tree)
        extra_tree["activities"]["act_extra"] = copy.deepcopy(extra_tree["activities"]["act_2"])
        extra_tree["activities"]["act_extra"]["id"] = "act_extra"
        serializer.validated_data["pipeline_tree"] = extra_tree
        with patch(
            "gcloud.core.apis.drf.viewsets.periodic_task.TaskTemplate.objects.filter",
            return_value=SimpleNamespace(first=lambda: template),
        ), patch("gcloud.core.apis.drf.viewsets.periodic_task.replace_template_id"), patch(
            "gcloud.core.apis.drf.viewsets.periodic_task.validate_web_pipeline_tree"
        ):
            with self.assertRaises(APIException):
                PeriodicTaskViewSet._handle_serializer(request, serializer)

    def test_periodic_task_common_template_applies_tenant_filter(self):
        template_tree = _build_two_node_tree()
        template = SimpleNamespace(
            pipeline_template_id="pt_common",
            pipeline_tree=template_tree,
            version="v1",
            bind_business=lambda tree, project, **kwargs: None,
        )
        request = SimpleNamespace(user=SimpleNamespace(username="alice", tenant_id="tenant-a"))
        serializer = SimpleNamespace(
            instance=None,
            validated_data={
                "template_source": "common",
                "template_id": 9,
                "project": SimpleNamespace(id=10, tenant_id="tenant-a"),
                "pipeline_tree": copy.deepcopy(template_tree),
                "name": "common_ptask",
            },
        )
        with patch(
            "gcloud.core.apis.drf.viewsets.periodic_task.CommonTemplate.objects.usable_by",
            return_value=template,
        ) as mock_filter, patch("gcloud.core.apis.drf.viewsets.periodic_task.replace_template_id"), patch(
            "gcloud.core.apis.drf.viewsets.periodic_task.validate_web_pipeline_tree"
        ):
            PeriodicTaskViewSet._handle_serializer(request, serializer)

        mock_filter.assert_called_once_with(serializer.validated_data["project"], 9)

    def test_apigw_create_template_validates_template_executor_proxy(self):
        from gcloud.apigw.views.create_template import create_template

        raw_view = create_template
        while hasattr(raw_view, "__wrapped__"):
            raw_view = raw_view.__wrapped__

        tree = _build_two_node_tree()
        req_other = SimpleNamespace(
            body=json.dumps({"name": "t1", "pipeline_tree": tree, "executor_proxy": "bob"}).encode("utf-8"),
            project=SimpleNamespace(id=10, tenant_id="t1"),
            user=SimpleNamespace(username="alice", tenant_id="t1"),
        )
        with patch("gcloud.apigw.views.create_template.draw_pipeline"):
            resp_other = raw_view(req_other, project_id=10)
        self.assertFalse(resp_other["result"])
        self.assertEqual(resp_other["code"], err_code.REQUEST_PARAM_INVALID.code)

        req_bad_type = SimpleNamespace(
            body=json.dumps({"name": "t1", "pipeline_tree": tree, "executor_proxy": ["alice"]}).encode("utf-8"),
            project=SimpleNamespace(id=10, tenant_id="t1"),
            user=SimpleNamespace(username="alice", tenant_id="t1"),
        )
        with patch("gcloud.apigw.views.create_template.draw_pipeline"):
            resp_bad_type = raw_view(req_bad_type, project_id=10)
        self.assertFalse(resp_bad_type["result"])
        self.assertEqual(resp_bad_type["code"], err_code.REQUEST_PARAM_INVALID.code)

        req_self = SimpleNamespace(
            body=json.dumps({"name": "t1", "pipeline_tree": tree, "executor_proxy": "alice"}).encode("utf-8"),
            project=SimpleNamespace(id=10, tenant_id="t1"),
            user=SimpleNamespace(username="alice", tenant_id="t1"),
        )
        fake_pt = SimpleNamespace(template_id="pt-1")
        fake_tmpl = SimpleNamespace(
            id=101,
            project_id=10,
            pipeline_template_id="pt-1",
            name="t1",
            category="Default",
            creator="alice",
            create_time=None,
            edit_time=None,
            editor="alice",
            pipeline_tree=tree,
        )
        with patch("gcloud.apigw.views.create_template.draw_pipeline"), patch(
            "gcloud.apigw.views.create_template.transaction.atomic"
        ), patch(
            "gcloud.apigw.views.create_template.TemplateManager.create_pipeline",
            return_value={"result": True, "data": fake_pt, "message": ""},
        ), patch(
            "gcloud.apigw.views.create_template.TaskTemplate.objects.create",
            return_value=fake_tmpl,
        ) as mock_create, patch(
            "gcloud.apigw.views.create_template.post_template_save_commit.send"
        ):
            resp_self = raw_view(req_self, project_id=10)
        self.assertTrue(resp_self["result"], msg=resp_self)
        self.assertEqual(mock_create.call_args.kwargs["executor_proxy"], "alice")

    def test_apigw_create_task_rebuilds_pipeline_tree_from_template(self):
        template_tree = _build_two_node_tree(act1_optional=False, act2_optional=True)
        submitted_tree = copy.deepcopy(template_tree)
        submitted_tree["activities"]["act_1"]["component"]["code"] = "other_plugin"
        submitted_tree["activities"]["act_1"]["component"]["data"]["bk_timing"]["value"] = "999"
        submitted_tree["activities"].pop("act_2")
        submitted_tree["constants"]["${visible_var}"]["value"] = "from_tree"
        submitted_tree["constants"]["${hidden_var}"]["value"] = "changed_hidden"

        tmpl = SimpleNamespace(
            id=1,
            pipeline_template_id="pt1",
            pipeline_tree=template_tree,
            category="Default",
            get_pipeline_tree_by_version=lambda: copy.deepcopy(template_tree),
        )
        request = SimpleNamespace(
            body=json.dumps(
                {
                    "name": "api_task",
                    "pipeline_tree": submitted_tree,
                    "constants": {"${visible_var}": "from_constants"},
                }
            ).encode("utf-8"),
            project=SimpleNamespace(id=10, bk_biz_id=100),
            user=SimpleNamespace(username="alice", tenant_id="t1"),
            app=SimpleNamespace(bk_app_code="app_code"),
        )
        raw_view = create_task
        while hasattr(raw_view, "__wrapped__"):
            raw_view = raw_view.__wrapped__

        captured = {}

        def _fake_create_pipeline_instance(template, **kwargs):
            captured["pipeline_tree"] = kwargs["pipeline_tree"]
            return SimpleNamespace(id=55)

        fake_task = SimpleNamespace(
            id=88,
            url="/task/88/",
            flow_type="common",
            pipeline_tree={},
            pipeline_instance=SimpleNamespace(instance_id="p-88", execution_data={}),
        )
        with patch(
            "gcloud.apigw.views.create_task.TaskTemplate.objects.select_related",
            return_value=SimpleNamespace(get=lambda **kwargs: tmpl),
        ), patch("gcloud.apigw.views.create_task.jsonschema.validate"), patch(
            "gcloud.apigw.views.create_task.TaskFlowInstance.objects.create_pipeline_instance",
            side_effect=_fake_create_pipeline_instance,
        ), patch(
            "gcloud.apigw.views.create_task.TaskFlowInstance.objects.create",
            return_value=fake_task,
        ), patch(
            "gcloud.apigw.views.create_task.EngineConfig.objects.get_engine_ver",
            return_value=2,
        ), patch(
            "gcloud.apigw.views.create_task.AutoRetryNodeStrategyCreator.batch_create_strategy"
        ), patch(
            "gcloud.apigw.views.create_task.TimeoutNodeConfig.objects.batch_create_node_timeout_config"
        ), patch(
            "gcloud.apigw.views.create_task.bk_audit_add_event_on_commit"
        ):
            resp = raw_view(request, template_id=1, project_id=10)

        self.assertTrue(resp["result"], msg=resp)
        rebuilt = captured["pipeline_tree"]
        self.assertEqual(list(rebuilt["activities"].keys()), ["act_1"])
        self.assertEqual(rebuilt["activities"]["act_1"]["component"]["code"], "sleep_timer")
        self.assertEqual(rebuilt["activities"]["act_1"]["component"]["data"]["bk_timing"]["value"], "${visible_var}")
        self.assertEqual(rebuilt["constants"]["${visible_var}"]["value"], "from_constants")
        self.assertEqual(rebuilt["constants"]["${hidden_var}"]["value"], "default_hidden")

        # Extra activity not present in template is rejected
        extra_tree = copy.deepcopy(template_tree)
        extra_tree["activities"]["act_extra"] = copy.deepcopy(extra_tree["activities"]["act_2"])
        extra_tree["activities"]["act_extra"]["id"] = "act_extra"
        req_extra = SimpleNamespace(
            body=json.dumps({"name": "api_task", "pipeline_tree": extra_tree}).encode("utf-8"),
            project=SimpleNamespace(id=10, bk_biz_id=100),
            user=SimpleNamespace(username="alice", tenant_id="t1"),
            app=SimpleNamespace(bk_app_code="app_code"),
        )
        with patch(
            "gcloud.apigw.views.create_task.TaskTemplate.objects.select_related",
            return_value=SimpleNamespace(get=lambda **kwargs: tmpl),
        ), patch("gcloud.apigw.views.create_task.jsonschema.validate"):
            resp_extra = raw_view(req_extra, template_id=1, project_id=10)
        self.assertFalse(resp_extra["result"])
        self.assertEqual(resp_extra["code"], err_code.REQUEST_PARAM_INVALID.code)

    def test_fast_create_task_rejects_invalid_executor_proxy(self):
        bad_tree = _build_two_node_tree(act1_proxy="bob")
        request = SimpleNamespace(
            params_json={"name": "fast_task", "pipeline_tree": bad_tree},
            project=SimpleNamespace(id=10),
            user=SimpleNamespace(username="alice", tenant_id="t1"),
        )
        raw_view = fast_create_task
        while hasattr(raw_view, "__wrapped__"):
            raw_view = raw_view.__wrapped__
        resp = raw_view(request, project_id=10)
        self.assertFalse(resp["result"])
        self.assertEqual(resp["code"], err_code.REQUEST_PARAM_INVALID.code)

    def test_apigw_create_task_rejects_invalid_executor_proxy(self):
        template_tree = _build_two_node_tree(act1_proxy="")
        bad_tree = _build_two_node_tree(act1_proxy="bob")
        tmpl = SimpleNamespace(id=1, pipeline_tree=template_tree, category="Default")
        request = SimpleNamespace(
            body=json.dumps({"name": "api_task", "pipeline_tree": bad_tree}).encode("utf-8"),
            project=SimpleNamespace(id=10, bk_biz_id=100),
            user=SimpleNamespace(username="alice", tenant_id="t1"),
            app=SimpleNamespace(bk_app_code="app_code"),
        )
        raw_view = create_task
        while hasattr(raw_view, "__wrapped__"):
            raw_view = raw_view.__wrapped__
        with patch(
            "gcloud.apigw.views.create_task.TaskTemplate.objects.select_related",
            return_value=SimpleNamespace(get=lambda **kwargs: tmpl),
        ), patch("gcloud.apigw.views.create_task.jsonschema.validate"), patch(
            "gcloud.apigw.views.create_task.validate_web_pipeline_tree"
        ):
            resp = raw_view(request, template_id=1, project_id=10)
        self.assertFalse(resp["result"])
        self.assertEqual(resp["code"], err_code.REQUEST_PARAM_INVALID.code)


class _DummyRegularService(BasePluginService):
    enable_plugin_span = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setup_runtime_attrs(id="node_1")
        self.executed = False
        self.scheduled = False

    def plugin_execute(self, data, parent_data):
        self.executed = True
        return True

    def plugin_schedule(self, data, parent_data, callback_data=None):
        self.scheduled = True
        return True


class PluginBizScopeValidationTestCase(SimpleTestCase):
    def test_get_task_biz_cc_id_prefers_parent_data(self):
        data = DataObject(inputs={"biz_cc_id": 200})
        parent_data = DataObject(inputs={"biz_cc_id": 100})
        self.assertEqual(get_task_biz_cc_id(data, parent_data), 100)

        empty_parent = DataObject(inputs={})
        self.assertEqual(get_task_biz_cc_id(data, empty_parent), 200)

    def test_regular_plugin_rejects_mismatched_biz_cc_id_in_execute_and_schedule(self):
        service = _DummyRegularService()
        data = DataObject(inputs={"biz_cc_id": 200})
        parent_data = DataObject(inputs={"biz_cc_id": 100})

        self.assertFalse(service.execute(data, parent_data))
        self.assertFalse(service.executed)
        self.assertIn("200", data.get_one_of_outputs("ex_data"))
        self.assertIn("100", data.get_one_of_outputs("ex_data"))

        schedule_data = DataObject(inputs={"biz_cc_id": 200})
        self.assertFalse(service.schedule(schedule_data, parent_data))
        self.assertFalse(service.scheduled)
        self.assertTrue(schedule_data.get_one_of_outputs("ex_data"))

    def test_regular_plugin_allows_matching_or_absent_biz_cc_id(self):
        service = _DummyRegularService()
        data = DataObject(inputs={"biz_cc_id": "100"})
        parent_data = DataObject(inputs={"biz_cc_id": 100})
        self.assertTrue(service.execute(data, parent_data))
        self.assertTrue(service.executed)

        service2 = _DummyRegularService()
        self.assertTrue(service2.execute(DataObject(inputs={"biz_cc_id": 200}), DataObject(inputs={})))
        self.assertTrue(service2.executed)

        service3 = _DummyRegularService()
        self.assertTrue(service3.execute(DataObject(inputs={}), DataObject(inputs={"biz_cc_id": 100})))
        self.assertTrue(service3.executed)

    def test_cross_biz_allowlisted_plugin_is_permitted(self):
        service = AllBizJobFastExecuteScriptComponent.bound_service()
        data = DataObject(inputs={"biz_cc_id": 999})
        parent_data = DataObject(inputs={"biz_cc_id": 100})
        self.assertTrue(service._validate_biz_cc_id(data, parent_data))


class GenerateProcessWithAgentProjectBizBindingTestCase(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.project_t1 = Project.objects.create(name="proj-t1", creator="alice", bk_biz_id=501, tenant_id="t1")
        self.project_t2 = Project.objects.create(name="proj-t2", creator="bob", bk_biz_id=502, tenant_id="t2")
        ProjectConfig.objects.create(
            project_id=self.project_t1.id, custom_display_configs={"enable_agent_generate": True}
        )

    def _call_view(self, payload, tenant_id="t1", username="alice"):
        request = self.factory.post(
            "/tasktmpl/api/generate_process_with_agent/",
            data=json.dumps(payload),
            content_type="application/json",
        )
        request.user = SimpleNamespace(username=username, tenant_id=tenant_id, is_authenticated=True)
        with patch("gcloud.tasktmpl3.apis.django.api.AgentGenerateProcessInterceptor.process"):
            return generate_process_with_agent(request)

    def test_requires_project_id_and_rejects_cross_tenant_project(self):
        resp_missing = self._call_view({"prompt": "create flow", "bk_biz_id": 999})
        self.assertFalse(json.loads(resp_missing.content)["result"])
        self.assertEqual(json.loads(resp_missing.content)["code"], err_code.REQUEST_PARAM_INVALID.code)

        resp_invalid = self._call_view({"prompt": "create flow", "project_id": "invalid"})
        self.assertFalse(json.loads(resp_invalid.content)["result"])
        self.assertEqual(json.loads(resp_invalid.content)["code"], err_code.REQUEST_PARAM_INVALID.code)

        resp_other_tenant = self._call_view({"prompt": "create flow", "project_id": self.project_t2.id}, tenant_id="t1")
        self.assertEqual(resp_other_tenant.status_code, 403)
        self.assertFalse(json.loads(resp_other_tenant.content)["result"])

    def test_always_uses_project_bk_biz_id_instead_of_request_bk_biz_id(self):
        with patch(
            "gcloud.tasktmpl3.apis.django.api.generate_pipeline_tree", return_value={"activities": {}}
        ) as mock_gen:
            resp = self._call_view(
                {"prompt": "create flow", "project_id": self.project_t1.id, "bk_biz_id": 999999},
                tenant_id="t1",
                username="alice",
            )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(json.loads(resp.content)["result"])
        mock_gen.assert_called_once_with("create flow", self.project_t1.bk_biz_id, "alice")
