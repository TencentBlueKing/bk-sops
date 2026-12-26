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

from django.test import SimpleTestCase
from mock import MagicMock, patch

from gcloud.apigw.views.get_node_job_executed_log import fetch_node_job_executed_log
from gcloud.exceptions import APIError


class FetchNodeJobExecutedLogTest(SimpleTestCase):
    def setUp(self):
        self.node = MagicMock(inputs={}, outputs={})
        for name in ("get_client_by_username", "get_job_instance_log"):
            patcher = patch("gcloud.apigw.views.get_node_job_executed_log." + name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        self.get_job_instance_log.return_value = {"result": True, "data": "log"}

    def fetch(self, code, **kwargs):
        return fetch_node_job_executed_log(
            "node", 5, "tenant-a", username="tester", component_code=code, execution_data=self.node, **kwargs
        )

    def test_file_instances_and_legacy_outputs(self):
        for outputs, expected in [
            ({"job_instance_id_list": [1, 2], "job_inst_id": 3}, [1, 2]),
            ({"job_inst_id_list": [3, 4]}, [3, 4]),
            ({"job_instance_id_list": [], "job_inst_id": 5}, [5]),
        ]:
            with self.subTest(outputs=outputs):
                self.node.outputs = outputs
                self.get_job_instance_log.reset_mock()
                result = self.fetch("job_push_local_files")
                self.assertEqual(result["logs"], "\n".join(["log"] * len(expected)))
                self.assertEqual([c[0][3] for c in self.get_job_instance_log.call_args_list], expected)

    def test_missing_instance_does_not_call_job(self):
        for code in ("job_fast_push_file", "job_fast_execute_script", None):
            self.assertFalse(self.fetch(code)["result"])
        self.node.outputs = {"job_instance_id_list": [None]}
        self.assertFalse(self.fetch("job_fast_push_file")["result"])
        self.get_job_instance_log.assert_not_called()

    def test_component_code_is_optional_for_file_outputs(self):
        self.node.outputs = {"job_instance_id_list": [1, 2]}
        self.assertEqual(self.fetch(None)["logs"], "log\nlog")

    def test_failure_does_not_return_partial_logs(self):
        self.node.outputs = {"job_instance_id_list": [1, 2]}
        self.get_job_instance_log.side_effect = [
            {"result": True, "data": "first"},
            {"result": False, "message": "denied"},
        ]
        self.assertEqual(self.fetch("job_fast_push_file"), {"result": False, "message": "denied", "logs": ""})

    @patch("gcloud.apigw.views.get_node_job_executed_log.has_biz_set")
    def test_scope_without_component_code(self, has_biz_set):
        self.node.outputs = {"job_inst_id": 7}
        self.node.inputs = {"biz_cc_id": 8}
        self.assertTrue(self.fetch(None)["result"])
        self.assertEqual(self.get_job_instance_log.call_args[0][4:7], (8, None, "biz"))
        has_biz_set.assert_not_called()

        self.node.inputs["all_biz_job_config"] = {"all_biz_cc_id": "21"}
        for exists, scope in [(True, "biz_set"), (False, "biz")]:
            with self.subTest(scope=scope):
                has_biz_set.return_value = exists
                self.assertTrue(self.fetch(None)["result"])
                has_biz_set.assert_called_with("tenant-a", 21)
                self.assertEqual(self.get_job_instance_log.call_args[0][4:7], ("21", None, scope))

    @patch("gcloud.apigw.views.get_node_job_executed_log.has_biz_set")
    def test_biz_set_respects_tenant_and_explicit_scope(self, has_biz_set):
        self.node.outputs = {"job_inst_id": 7}
        self.node.inputs = {"all_biz_job_config": {"all_biz_cc_id": "21"}}
        for exists, scope in [(True, "biz_set"), (False, "biz")]:
            has_biz_set.return_value = exists
            self.assertTrue(self.fetch("all_biz_execute_job_plan")["result"])
            has_biz_set.assert_called_with("tenant-a", 21)
            self.assertEqual(self.get_job_instance_log.call_args[0][4:7], ("21", None, scope))

        has_biz_set.reset_mock()
        self.node.inputs = {"all_biz_cc_id": 32}
        self.assertTrue(self.fetch("all_biz_job_fast_push_file", job_scope_type="biz_set")["result"])
        has_biz_set.assert_not_called()
        self.assertEqual(self.get_job_instance_log.call_args[0][4:7], (5, None, "biz_set"))

    @patch("gcloud.apigw.views.get_node_job_executed_log.has_biz_set")
    def test_biz_set_lookup_failure_stops_before_job(self, has_biz_set):
        self.node.inputs = {"all_biz_cc_id": 21}
        self.node.outputs = {"job_inst_id": 7}
        has_biz_set.side_effect = APIError(system="cc", api="list_business_set", message="cc error", result={})
        self.assertFalse(self.fetch("all_biz_job_fast_execute_script")["result"])
        self.get_job_instance_log.assert_not_called()

    @patch("pipeline_plugins.components.utils.cc.get_bk_username_by_tenant", return_value="admin")
    @patch("pipeline_plugins.components.utils.cc.get_client_by_username")
    def test_biz_set_lookup_preserves_empty_and_nonempty_results(self, cc_client, username):
        self.node.inputs = {"all_biz_cc_id": 21}
        self.node.outputs = {"job_inst_id": 7}
        for info, scope in [(None, "biz"), ([], "biz"), ([{"bk_biz_set_id": 21}], "biz_set")]:
            with self.subTest(info=info):
                cc_client.return_value.api.list_business_set.return_value = {"result": True, "data": {"info": info}}
                self.assertTrue(self.fetch(None)["result"])
                self.assertEqual(self.get_job_instance_log.call_args[0][4:7], (21, None, scope))
