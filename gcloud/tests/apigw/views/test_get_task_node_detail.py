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
    def test_history_limit(self, get_project):
        url = self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID)
        for mcp, header, limit, expected in [
            (False, "false", "0", [1, 2, 3, 4]),
            (False, "true", None, [2, 3, 4]),
            (False, "true", "1", [4]),
            (False, "true", "0", []),
            (True, "false", "0", []),
            (True, "true", "invalid", [2, 3, 4]),
        ]:
            with self.subTest(mcp=mcp, header=header, limit=limit):
                params = {"node_id": TEST_NODE_ID, "component_code": TEST_COMPONENT_CODE}
                if limit is not None:
                    params["max_histories"] = limit
                result = {"result": True, "data": {"histories": [1, 2, 3, 4], "state": "FINISHED"}}
                task = MockTaskFlowInstance(get_node_detail_return=result)
                with mock.patch(TASKINSTANCE_GET, return_value=task), mock.patch(
                    "gcloud.apigw.decorators.is_mcp_request", return_value=mcp
                ):
                    response = self.client.get(url, params, HTTP_X_BK_SOPS_COMPACT=header)
                self.assertEqual(response.json()["data"], {"histories": expected, "state": "FINISHED"})

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=TEST_PROJECT_ID, bk_biz_id=TEST_BIZ_CC_ID))
    @mock.patch(TASKINSTANCE_GET)
    @mock.patch("gcloud.taskflow3.domains.dispatchers.node.bamboo_engine_api.get_children_states")
    def test_nested_node_requires_matching_path(self, states, get_task, get_project):
        task = get_task.return_value = TaskFlowInstance(
            id=TEST_TASKFLOW_ID,
            engine_ver=2,
            pipeline_instance=PipelineInstance(
                execution_snapshot=Snapshot(id=1), tree_info=TreeInfo(data={"node_id_set": [TEST_NODE_ID]})
            ),
        )
        task.pipeline_instance.execution_snapshot.data = {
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
