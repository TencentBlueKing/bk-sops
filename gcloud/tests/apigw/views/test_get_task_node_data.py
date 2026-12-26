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
from pipeline.models import PipelineInstance, Snapshot, TreeInfo

from gcloud import err_code
from gcloud.taskflow3.models import TaskFlowInstance
from gcloud.tests.mock import *  # noqa
from gcloud.tests.mock_settings import *  # noqa

from .utils import APITest

TEST_PROJECT_ID = "1"
TEST_PROJECT_NAME = "biz name"
TEST_BIZ_CC_ID = "2"
TEST_TASKFLOW_ID = "3"
TEST_NODE_ID = "TEST_NODE_ID"
TEST_COMPONENT_CODE = "TEST_COMPONENT_CODE"
TEST_LOOP = "TEST_LOOP"
GET_NODE_DATA_RETURN = {"result": True, "data": "data", "message": "message", "code": err_code.SUCCESS.code}


class GetTaskNodeDataAPITest(APITest):
    def url(self):
        return "/apigw/get_task_node_data/{project_id}/{task_id}/"

    @patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    @patch(
        TASKINSTANCE_GET,
        MagicMock(return_value=MockTaskFlowInstance(id=TEST_TASKFLOW_ID)),
    )
    def test_get_task_node_data__subprocess_stack_invalid(self):
        response = self.client.get(
            path=self.url().format(project_id=TEST_PROJECT_ID, task_id=TEST_TASKFLOW_ID),
            data={
                "node_id": TEST_NODE_ID,
                "component_code": TEST_COMPONENT_CODE,
                "loop": TEST_LOOP,
                "subprocess_stack": "invalid array",
            },
        )

        data = json.loads(response.content)

        self.assertFalse(data["result"])
        self.assertTrue("message" in data)
        self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code)

    @patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    def test_get_task_node_data__success(self):
        task_instance = MagicMock()
        task_instance.id = TEST_TASKFLOW_ID
        task_instance.get_node_data = MagicMock(return_value=GET_NODE_DATA_RETURN)

        with patch(
            TASKINSTANCE_GET,
            MagicMock(return_value=task_instance),
        ):

            response = self.client.get(
                path=self.url().format(project_id=TEST_PROJECT_ID, task_id=TEST_TASKFLOW_ID),
                data={
                    "node_id": TEST_NODE_ID,
                    "component_code": TEST_COMPONENT_CODE,
                    "loop": TEST_LOOP,
                },
            )

        data = json.loads(response.content)

        self.assertTrue(data["result"])
        self.assertEqual(data["code"], err_code.SUCCESS.code)
        self.assertEqual(data["data"], GET_NODE_DATA_RETURN["data"])

        task_instance.get_node_data.assert_called_once_with(TEST_NODE_ID, "", TEST_COMPONENT_CODE, [], TEST_LOOP)

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=TEST_PROJECT_ID, bk_biz_id=TEST_BIZ_CC_ID))
    @mock.patch(TASKINSTANCE_GET)
    @mock.patch("gcloud.taskflow3.domains.dispatchers.node.bamboo_engine_api")
    def test_nested_node_requires_matching_path(self, engine, get_task, get_project):
        task = get_task.return_value = TaskFlowInstance(
            id=TEST_TASKFLOW_ID,
            engine_ver=2,
            pipeline_instance=PipelineInstance(
                execution_snapshot=Snapshot(id=1), tree_info=TreeInfo(data={"node_id_set": [TEST_NODE_ID]})
            ),
        )
        child = {
            "start_event": {"id": "start"},
            "end_event": {"id": "end"},
            "activities": {TEST_NODE_ID: {"type": "ServiceActivity"}},
            "gateways": {},
        }
        task.pipeline_instance.execution_snapshot.data = dict(child, activities={"sub": {"pipeline": child}})
        engine.get_children_states.return_value = MagicMock(result=True, data={TEST_NODE_ID: {"loop": 1}})
        url = self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID)
        for params in ({}, {"subprocess_stack": '["missing"]'}, {"subprocess_stack": "[{}]"}):
            with self.subTest(params=params):
                response = self.client.get(url, {"node_id": TEST_NODE_ID, **params})
                self.assertEqual(response.status_code, 200)
                result = json.loads(response.content)
                self.assertFalse(result["result"])
                self.assertEqual(result["code"], err_code.REQUEST_PARAM_INVALID.code)

        engine.get_execution_data.assert_not_called()
        engine.get_execution_data.return_value = MagicMock(
            result=True, data={"inputs": {"key": "value"}, "outputs": {}}
        )
        response = self.client.get(url, {"node_id": TEST_NODE_ID, "subprocess_stack": '["sub"]'})
        result = json.loads(response.content)
        self.assertTrue(result["result"], result)
        self.assertEqual(result["data"]["inputs"], {"key": "value"})

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=TEST_PROJECT_ID, bk_biz_id=TEST_BIZ_CC_ID))
    @mock.patch(TASKINSTANCE_GET)
    @mock.patch(TASKFLOW_DISPATCHERS_NODE_PIPELINE_API)
    def test_started_v1_node_requires_matching_path(self, engine, get_task, get_project):
        task = get_task.return_value = TaskFlowInstance(
            id=TEST_TASKFLOW_ID,
            engine_ver=1,
            pipeline_instance=PipelineInstance(
                execution_snapshot=Snapshot(id=1), tree_info=TreeInfo(data={"node_id_set": [TEST_NODE_ID]})
            ),
        )
        child = {
            "start_event": {"id": "start"},
            "end_event": {"id": "end"},
            "activities": {TEST_NODE_ID: {"type": "ServiceActivity"}},
            "gateways": {},
        }
        task.pipeline_instance.execution_snapshot.data = dict(child, activities={"sub": {"pipeline": child}})
        engine.get_status_tree.return_value = {"loop": 1, "state": "FINISHED", "elapsed_time": 1}
        engine.get_inputs.return_value = {"key": "value"}
        engine.get_outputs.return_value = {"outputs": {}}
        engine.get_activity_histories.return_value = []
        urls = [
            self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID),
            f"/apigw/get_task_node_detail/{TEST_TASKFLOW_ID}/{TEST_PROJECT_ID}/",
        ]
        for url in urls:
            for extra in ({}, {"component_code": TEST_COMPONENT_CODE}):
                for stack in ("[]", '["missing"]'):
                    with self.subTest(url=url, extra=extra, stack=stack):
                        params = {"node_id": TEST_NODE_ID, "subprocess_stack": stack, **extra}
                        result = self.client.get(url, params).json()
                        self.assertFalse(result["result"])
                        self.assertEqual(result["code"], err_code.REQUEST_PARAM_INVALID.code)

        engine.get_inputs.assert_not_called()
        engine.get_outputs.assert_not_called()
        engine.get_activity_histories.assert_not_called()
        for url in urls:
            result = self.client.get(url, {"node_id": TEST_NODE_ID, "subprocess_stack": '["sub"]'}).json()
            self.assertTrue(result["result"], result)
            self.assertEqual(result["data"]["inputs"], {"key": "value"})

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=TEST_PROJECT_ID, bk_biz_id=TEST_BIZ_CC_ID))
    @mock.patch(TASKINSTANCE_GET)
    def test_missing_snapshot_is_not_an_invalid_path(self, get_task, get_project):
        get_task.return_value = TaskFlowInstance(id=TEST_TASKFLOW_ID, pipeline_instance=PipelineInstance())
        for url in (
            self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID),
            f"/apigw/get_task_node_detail/{TEST_TASKFLOW_ID}/{TEST_PROJECT_ID}/",
        ):
            with self.subTest(url=url):
                result = self.client.get(url, {"node_id": TEST_NODE_ID}).json()
                self.assertFalse(result["result"])
                self.assertEqual(result["code"], err_code.UNKNOWN_ERROR.code)
