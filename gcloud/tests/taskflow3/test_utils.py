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
from django.test import TestCase

from gcloud.taskflow3.models import AutoRetryNodeStrategy
from gcloud.taskflow3.utils import (
    extract_nodes_by_statuses,
    get_failed_nodes_info,
    parse_node_timeout_configs,
    validate_executor_proxy,
)


class UtilsTestCase(TestCase):
    def setUp(self):
        self.arn_instance = AutoRetryNodeStrategy.objects.create(
            taskflow_id=1, root_pipeline_id="root_pipeline_id", node_id="act_1", max_retry_times=5
        )
        self.arn_instance.save()

    def tearDown(self):
        self.arn_instance.delete()

    def test_parse_node_timeout_configs_success(self):
        pipeline_tree = {
            "activities": {
                "act_1": {
                    "type": "ServiceActivity",
                    "timeout_config": {"enable": True, "seconds": 2, "action": "forced_fail"},
                },
                "act_2": {
                    "type": "ServiceActivity",
                    "timeout_config": {"enable": True, "seconds": 2, "action": "forced_fail_and_skip"},
                },
            }
        }
        parse_configs = [
            {"action": "forced_fail", "node_id": "act_1", "timeout": 2},
            {"action": "forced_fail_and_skip", "node_id": "act_2", "timeout": 2},
        ]
        parse_result = parse_node_timeout_configs(pipeline_tree)
        self.assertEqual(parse_result["result"], True)
        self.assertEqual(parse_result["data"], parse_configs)

    def test_parse_node_timeout_configs_fail_and_ignore(self):
        pipeline_tree = {
            "activities": {
                "act_1": {
                    "type": "ServiceActivity",
                    "timeout_config": {"enable": True, "seconds": "test_fail", "action": "forced_fail"},
                },
                "act_2": {
                    "type": "ServiceActivity",
                    "timeout_config": {"enable": True, "seconds": 2, "action": "forced_fail_and_skip"},
                },
            }
        }
        parse_configs = [
            {"action": "forced_fail_and_skip", "node_id": "act_2", "timeout": 2},
        ]
        parse_result = parse_node_timeout_configs(pipeline_tree)
        self.assertEqual(parse_result["result"], True)
        self.assertEqual(parse_result["data"], parse_configs)

    def test_extract_nodes_from_status_tree(self):
        status_tree = {
            "id": "root_pipeline_id",
            "children": {
                "act_1": {"id": "act_1", "state": "FINISHED", "children": {}},
                "act_2": {
                    "id": "act_2",
                    "state": "FAILED",
                    "children": {
                        "act_2_1": {"id": "act_2_1", "state": "FINISHED", "children": {}},
                        "act_2_2": {"id": "act_2_2", "state": "FAILED", "children": {}},
                    },
                },
                "act_3": {"id": "act_3", "state": "FINISHED", "children": {}},
            },
            "state": "FAILED",
        }
        failed_nodes = extract_nodes_by_statuses(status_tree, ["FAILED"])
        self.assertEqual(failed_nodes, ["act_2", "act_2_2"])

        # get all
        all_nodes = extract_nodes_by_statuses(status_tree)
        self.assertEqual(all_nodes, ["act_1", "act_2", "act_2_1", "act_2_2", "act_3"])

    def test_get_failed_nodes_info(self):
        FAILED_NODES_INFO = {
            "act_1": {
                "node_id": "act_1",
                "auto_retry_times": self.arn_instance.retry_times,
                "max_auto_retry_times": self.arn_instance.max_retry_times,
            },
            "act_2": {},
        }
        failed_nodes_info = get_failed_nodes_info("root_pipeline_id", ["act_1", "act_2"])
        self.assertEqual(failed_nodes_info, FAILED_NODES_INFO)


class ValidateExecutorProxyTestCase(TestCase):
    """SOPS-02：节点执行代理人只能是空、当前用户或模板原值。"""

    @staticmethod
    def _activity(node_id, executor_proxy=None, name=None, subprocess_tree=None):
        activity = {"id": node_id, "name": name or node_id, "type": "ServiceActivity"}
        if executor_proxy is not None:
            activity["executor_proxy"] = executor_proxy
        if subprocess_tree is not None:
            activity["type"] = "SubProcess"
            activity["pipeline"] = subprocess_tree
        return activity

    def _tree(self, *activities):
        return {"activities": {activity["id"]: activity for activity in activities}}

    def test_empty_and_self_proxy_are_allowed(self):
        pipeline_tree = self._tree(self._activity("act_1"), self._activity("act_2", executor_proxy="tester"))

        # 不抛异常即视为通过
        validate_executor_proxy(pipeline_tree, "tester")

    def test_other_user_proxy_is_rejected(self):
        pipeline_tree = self._tree(self._activity("act_1", executor_proxy="someone_else", name="脚本节点"))

        with self.assertRaisesRegex(ValueError, r"节点\[脚本节点\]的执行代理人\(someone_else\)不合法"):
            validate_executor_proxy(pipeline_tree, "tester")

    def test_template_original_proxy_is_allowed(self):
        template_tree = self._tree(self._activity("act_1", executor_proxy="proxy_owner"))
        pipeline_tree = self._tree(self._activity("act_1", executor_proxy="proxy_owner"))

        validate_executor_proxy(pipeline_tree, "tester", template_tree)

    def test_proxy_not_matching_template_original_is_rejected(self):
        template_tree = self._tree(self._activity("act_1", executor_proxy="proxy_owner"))
        pipeline_tree = self._tree(self._activity("act_1", executor_proxy="someone_else"))

        with self.assertRaisesRegex(ValueError, r"someone_else"):
            validate_executor_proxy(pipeline_tree, "tester", template_tree)

    def test_other_user_proxy_in_subprocess_is_rejected(self):
        subprocess_tree = self._tree(self._activity("sub_act_1", executor_proxy="someone_else", name="子流程节点"))
        pipeline_tree = self._tree(self._activity("act_1", executor_proxy="tester", subprocess_tree=subprocess_tree))

        with self.assertRaisesRegex(ValueError, r"节点\[子流程节点\]的执行代理人\(someone_else\)不合法"):
            validate_executor_proxy(pipeline_tree, "tester")

    def test_template_original_proxy_in_subprocess_is_allowed(self):
        subprocess_tree = self._tree(self._activity("sub_act_1", executor_proxy="proxy_owner"))
        template_tree = self._tree(self._activity("act_1", subprocess_tree=subprocess_tree))
        pipeline_tree = self._tree(self._activity("act_1", subprocess_tree=subprocess_tree))

        validate_executor_proxy(pipeline_tree, "tester", template_tree)

    def test_mixed_proxies_are_rejected_when_any_node_is_invalid(self):
        pipeline_tree = self._tree(
            self._activity("act_1", executor_proxy="tester"),
            self._activity("act_2", executor_proxy=""),
            self._activity("act_3", executor_proxy="someone_else"),
        )

        with self.assertRaisesRegex(ValueError, r"someone_else"):
            validate_executor_proxy(pipeline_tree, "tester")

    def test_empty_pipeline_tree_is_allowed(self):
        validate_executor_proxy({}, "tester")
        validate_executor_proxy(None, "tester")
