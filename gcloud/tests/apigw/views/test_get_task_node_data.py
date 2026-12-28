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

TEST_PROJECT_ID = "1"
TEST_PROJECT_NAME = "biz name"
TEST_BIZ_CC_ID = "2"
TEST_TASKFLOW_ID = "3"
TEST_NODE_ID = "TEST_NODE_ID"
TEST_COMPONENT_CODE = "TEST_COMPONENT_CODE"
TEST_LOOP = "TEST_LOOP"
GET_NODE_DATA_RETURN = {"result": True, "data": "data", "message": "message"}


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
        task = get_task.return_value
        task.engine_ver = 2
        task.has_node.return_value = True
        task._validate_node_query = TaskFlowInstance._validate_node_query.__get__(task)
        task.get_node_data = TaskFlowInstance.get_node_data.__get__(task)
        child = {
            "start_event": {"id": "start"},
            "end_event": {"id": "end"},
            "activities": {TEST_NODE_ID: {"type": "ServiceActivity"}},
            "gateways": {},
        }
        task.pipeline_instance.execution_data = dict(child, activities={"sub": {"pipeline": child}})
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
