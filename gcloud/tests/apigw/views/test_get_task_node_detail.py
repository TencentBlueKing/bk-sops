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


import ujson as json

from gcloud import err_code
from gcloud.taskflow3.models import TaskFlowInstance
from gcloud.tests.mock import *  # noqa
from gcloud.tests.mock_settings import *  # noqa

from .utils import APITest

TEST_PROJECT_ID = "123"
TEST_PROJECT_NAME = "biz name"
TEST_BIZ_CC_ID = "123"
TEST_TASKFLOW_ID = "2"
TEST_NODE_ID = "node_id"
TEST_COMPONENT_CODE = "component_code"
TEST_SUBPROCESS_STACK = "[1, 2, 3]"
TEST_DATA = "data"
TEST_USERNAME = ""


class GetTaskNodeDetailAPITest(APITest):
    def url(self):
        return "/apigw/get_task_node_detail/{task_id}/{project_id}/"

    @mock.patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=456,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    def test_get_task_node_detail__success(self):
        mock_taskflow = MockTaskFlowInstance(get_node_detail_return={"result": True, "data": TEST_DATA})
        tree = self._node_pipeline()
        for sub_id in reversed(json.loads(TEST_SUBPROCESS_STACK)):
            tree = {"activities": {sub_id: {"pipeline": tree}}}
        mock_taskflow.pipeline_instance.execution_data = tree
        with mock.patch(TASKINSTANCE_GET, MagicMock(return_value=mock_taskflow)):
            assert_data = TEST_DATA
            response = self.client.get(
                path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID),
                data={
                    "node_id": TEST_NODE_ID,
                    "component_code": TEST_COMPONENT_CODE,
                    "subprocess_stack": TEST_SUBPROCESS_STACK,
                },
            )

            data = json.loads(response.content)

            self.assertTrue(data["result"], msg=data)
            self.assertEqual(data["data"], assert_data)
            mock_taskflow.get_node_detail.assert_called_once_with(
                component_code="component_code",
                loop=None,
                node_id="node_id",
                project_id=456,
                subprocess_stack=[1, 2, 3],
                username="",
            )

    @mock.patch(TASKINSTANCE_GET, MagicMock(side_effect=TaskFlowInstance.DoesNotExist()))
    def test_get_task_node_detail__taskflow_doest_not_exist(self):
        response = self.client.get(
            path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID),
            data={
                "node_id": TEST_NODE_ID,
                "component_code": TEST_COMPONENT_CODE,
                "subprocess_stack": TEST_SUBPROCESS_STACK,
            },
        )

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertTrue("message" in data)

    def test_get_task_node_detail__with_invalid_subprocess_stack(self):
        response = self.client.get(
            path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID),
            data={"node_id": TEST_NODE_ID, "component_code": TEST_COMPONENT_CODE, "subprocess_stack": "abcdefg"},
        )

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertTrue("message" in data)

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    @mock.patch(TASKINSTANCE_GET)
    def test_invalid_detail_parameters(self, get_task, get_project):
        url = self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID)
        get_task.return_value.get_node_detail.return_value = {"result": True, "data": {}}
        for params in (
            {"loop": "0"},
            {"loop": "bad"},
            {"loop": "-1"},
            {"subprocess_stack": "oops"},
            {"subprocess_stack": "{}"},
            {"subprocess_stack": "[{}]"},
        ):
            with self.subTest(params=params):
                response = self.client.get(url, {"node_id": TEST_NODE_ID, **params})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(json.loads(response.content)["code"], err_code.REQUEST_PARAM_INVALID.code)
        get_task.return_value.get_node_detail.assert_not_called()

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    @mock.patch(TASKINSTANCE_GET)
    @mock.patch("gcloud.taskflow3.domains.dispatchers.node.bamboo_engine_api.get_children_states")
    def test_missing_subprocess_returns_parameter_error(self, states, get_task, get_project):
        task = get_task.return_value
        task.engine_ver = 2
        task.pipeline_instance.execution_data = {"activities": {}}
        task._validate_node_query = TaskFlowInstance._validate_node_query.__get__(task)
        task.get_node_detail = TaskFlowInstance.get_node_detail.__get__(task)
        states.return_value = MagicMock(result=True, data={})
        url = self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID)
        response = self.client.get(url, {"node_id": TEST_NODE_ID, "subprocess_stack": '["missing"]'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)["code"], err_code.REQUEST_PARAM_INVALID.code)

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    @mock.patch(TASKINSTANCE_GET)
    @mock.patch("gcloud.apigw.decorators.is_mcp_request")
    def test_history_limit_only_applies_to_compact_responses(self, mcp, get_task, get_project):
        url = self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID)
        for is_mcp, compact, limit, expected in [
            (True, False, "0", []),
            (True, False, "1", [4]),
            (True, False, None, [2, 3, 4]),
            (False, False, "0", [1, 2, 3, 4]),
            (False, True, None, [2, 3, 4]),
            (False, True, "1", [4]),
            (False, True, "0", []),
            (True, True, "invalid", [2, 3, 4]),
        ]:
            with self.subTest(is_mcp=is_mcp, compact=compact, limit=limit):
                mcp.return_value = is_mcp
                get_task.return_value.get_node_detail.return_value = {
                    "result": True,
                    "data": {"histories": [1, 2, 3, 4]},
                }
                params = {"node_id": TEST_NODE_ID, "loop": "1"}
                if limit is not None:
                    params["max_histories"] = limit
                result = self.client.get(url, params, HTTP_X_BK_SOPS_COMPACT=str(compact)).json()
                self.assertEqual(result["data"]["histories"], expected)

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    @mock.patch(TASKINSTANCE_GET)
    @mock.patch("gcloud.taskflow3.domains.dispatchers.node.pipeline_api")
    @mock.patch("gcloud.taskflow3.domains.dispatchers.node.format_pipeline_status")
    def test_started_v1_node_checks_subprocess_path(self, format_status, engine, get_task, get_project):
        url = self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID)
        task = get_task.return_value
        task.engine_ver = 1
        task._validate_node_query = TaskFlowInstance._validate_node_query.__get__(task)
        task.get_node_detail = TaskFlowInstance.get_node_detail.__get__(task)
        child = self._node_pipeline()
        task.pipeline_instance.execution_data = dict(child, activities={"sub": {"pipeline": child}})
        engine.get_status_tree.return_value = {"loop": 1}
        engine.get_inputs.return_value = {}
        engine.get_outputs.return_value = {"outputs": {}}
        engine.get_activity_histories.return_value = []
        for stack in ['["missing"]', "[]"]:
            for extra in [{}, {"component_code": TEST_COMPONENT_CODE}]:
                with self.subTest(stack=stack, extra=extra):
                    params = {"node_id": TEST_NODE_ID, "subprocess_stack": stack, **extra}
                    result = json.loads(self.client.get(url, params).content)
                    self.assertEqual(result["code"], err_code.REQUEST_PARAM_INVALID.code)
        engine.get_inputs.assert_not_called()
        for extra in [{"subprocess_stack": '["sub"]'}, {}]:
            with self.subTest(extra=extra):
                result = json.loads(self.client.get(url, {"node_id": TEST_NODE_ID, **extra}).content)
                self.assertTrue(result["result"], result)

    @staticmethod
    def _node_pipeline():
        return {
            "start_event": {"id": "start"},
            "end_event": {"id": "end"},
            "activities": {TEST_NODE_ID: {"type": "ServiceActivity"}},
            "gateways": {},
        }

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    @mock.patch(TASKINSTANCE_GET)
    @mock.patch("gcloud.taskflow3.domains.dispatchers.node.pipeline_api")
    @mock.patch("gcloud.taskflow3.domains.dispatchers.node.bamboo_engine_api")
    @mock.patch("gcloud.taskflow3.domains.dispatchers.node.format_pipeline_status")
    def test_missing_past_loop_and_empty_current_retries(self, format_status, v2, v1, get_task, get_project):
        url = self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID)
        task = get_task.return_value
        task._validate_node_query = TaskFlowInstance._validate_node_query.__get__(task)
        task.get_node_detail = TaskFlowInstance.get_node_detail.__get__(task)
        task.pipeline_instance.execution_data = self._node_pipeline()
        v1.get_status_tree.return_value = {"loop": 2}
        v1.get_inputs.return_value = {}
        v1.get_outputs.return_value = {"outputs": {}}
        v1.get_activity_histories.return_value = []
        v2.get_children_states.return_value = MagicMock(result=True, data={TEST_NODE_ID: {"loop": 2}})
        v2.get_execution_data.return_value = MagicMock(result=True, data={"inputs": {}, "outputs": {}})
        v2.get_node_histories.return_value = MagicMock(result=True, data=[])
        for version in (1, 2):
            task.engine_ver = version
            with self.subTest(version=version, loop=1):
                response = self.client.get(url, {"node_id": TEST_NODE_ID, "loop": "1"})
                self.assertEqual(response.status_code, 200)
                result = json.loads(response.content)
                self.assertFalse(result["result"])
                self.assertEqual(result["code"], err_code.CONTENT_NOT_EXIST.code)
            with self.subTest(version=version, include_data=False):
                result = task.get_node_detail(
                    node_id=TEST_NODE_ID, username=TEST_USERNAME, subprocess_stack=[], loop=1, include_data=False
                )
                self.assertFalse(result["result"])
                self.assertEqual(result["code"], err_code.CONTENT_NOT_EXIST.code)
            with self.subTest(version=version, loop=2):
                result = json.loads(self.client.get(url, {"node_id": TEST_NODE_ID, "loop": "2"}).content)
                self.assertTrue(result["result"], result)
                self.assertEqual(result["data"]["histories"], [])

        v2.get_node_histories.return_value = MagicMock(result=False, data=None, message="failed", exc="error")
        for loop in (1, 2):
            with self.subTest(engine_error=True, loop=loop):
                result = task.get_node_detail(
                    node_id=TEST_NODE_ID, username=TEST_USERNAME, subprocess_stack=[], loop=loop, include_data=False
                )
                self.assertEqual(result["code"], err_code.UNKNOWN_ERROR.code)

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=TEST_PROJECT_ID, bk_biz_id=TEST_BIZ_CC_ID))
    @mock.patch(TASKINSTANCE_GET)
    @mock.patch("gcloud.taskflow3.domains.dispatchers.node.bamboo_engine_api.get_children_states")
    def test_nested_node_requires_matching_path(self, states, get_task, get_project):
        task = get_task.return_value
        task.engine_ver = 2
        task.has_node.return_value = True
        task._validate_node_query = TaskFlowInstance._validate_node_query.__get__(task)
        task.get_node_detail = TaskFlowInstance.get_node_detail.__get__(task)
        task.pipeline_instance.execution_data = {
            "start_event": {"id": "start"},
            "end_event": {"id": "end"},
            "activities": {"sub": {"pipeline": {"activities": {TEST_NODE_ID: {}}}}},
            "gateways": {},
        }
        states.return_value = MagicMock(result=True, data={})
        url = self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID)
        for params in ({}, {"subprocess_stack": '["missing"]'}, {"subprocess_stack": "[{}]"}):
            with self.subTest(params=params):
                response = self.client.get(url, {"node_id": TEST_NODE_ID, **params})
                self.assertEqual(response.status_code, 200)
                result = json.loads(response.content)
                self.assertFalse(result["result"])
                self.assertEqual(result["code"], err_code.REQUEST_PARAM_INVALID.code)
