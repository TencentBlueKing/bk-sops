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
from datetime import timezone

import ujson as json
from django.utils.timezone import override

from gcloud.tests.mock import *  # noqa
from gcloud.tests.mock_settings import *  # noqa

from .utils import APITest

TEST_PROJECT_ID = "123"
TEST_PROJECT_NAME = "biz name"
TEST_BIZ_CC_ID = "123"
TEST_TASKFLOW_ID = "2"
TEST_SUBPROCESS_STACK = "[1, 2, 3]"
TEST_SUBPROCESS_ID = "subprocess_id"

GET_TASK_STATUS_TASK_COMMAND_DISPATCHER = "gcloud.apigw.views.get_task_status.TaskCommandDispatcher"
GET_TASK_STATUS_EXTRACT_FAILED_NODES = "gcloud.apigw.views.get_task_status.extract_failed_nodes"
GET_TASK_STATUS_FAILED_NODES_INFO = "gcloud.apigw.views.get_task_status.get_failed_nodes_info"


class GetTaskStatusAPITest(APITest):
    def url(self):
        return "/apigw/get_task_status/{task_id}/{project_id}/"

    @mock.patch(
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
    def test_get_task_status__success(self):
        task = MagicMock()
        task.name = "task_name"
        dispatcher = MagicMock()
        dispatcher.get_task_status = MagicMock(
            return_value={"result": True, "code": 0, "data": {"state": "CREATED"}, "message": ""}
        )

        with mock.patch(TASKINSTANCE_GET, MagicMock(return_value=task)):
            with mock.patch(GET_TASK_STATUS_TASK_COMMAND_DISPATCHER, MagicMock(return_value=dispatcher)):
                response = self.client.get(path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID))

                data = json.loads(response.content)
                self.assertTrue(data["result"], msg=data)
                self.assertEqual(data["data"], {"name": task.name, "state": "CREATED"})

    @mock.patch(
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
    def test_get_task_status__created_with_failed_node_info(self):
        task = MagicMock()
        task.name = "created_task_name"
        dispatcher = MagicMock()
        dispatcher.get_task_status = MagicMock(
            return_value={
                "result": True,
                "code": 0,
                "data": {
                    "start_time": None,
                    "state": "CREATED",
                    "retry": 0,
                    "skip": 0,
                    "finish_time": None,
                    "elapsed_time": 0,
                    "children": {},
                },
                "message": "",
            }
        )
        mock_get_failed_nodes_info = MagicMock()

        with mock.patch(TASKINSTANCE_GET, MagicMock(return_value=task)):
            with mock.patch(GET_TASK_STATUS_TASK_COMMAND_DISPATCHER, MagicMock(return_value=dispatcher)):
                with mock.patch(GET_TASK_STATUS_FAILED_NODES_INFO, mock_get_failed_nodes_info):
                    response = self.client.get(
                        path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID),
                        data={"with_failed_node_info": "true"},
                    )

        data = json.loads(response.content)
        self.assertTrue(data["result"], msg=data)
        self.assertEqual(data["data"]["state"], "CREATED")
        self.assertEqual(data["data"]["name"], task.name)
        self.assertEqual(data["data"]["failed_node_info"], {})
        mock_get_failed_nodes_info.assert_not_called()

    @mock.patch(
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
    def test_get_task_status__with_id_extracts_failed_node_info(self):
        task = MagicMock()
        task.name = "failed_task_name"
        dispatcher = MagicMock()
        dispatcher.get_task_status = MagicMock(
            return_value={
                "result": True,
                "code": 0,
                "data": {"id": "root_pipeline_1", "state": "FAILED", "children": {}},
                "message": "",
            }
        )
        mock_extract_nodes = MagicMock(return_value=["node_1"])
        mock_failed_info = {"node_1": {"auto_retry_times": 1, "max_auto_retry_times": 3}}
        mock_get_failed_nodes_info = MagicMock(return_value=mock_failed_info)

        with mock.patch(TASKINSTANCE_GET, MagicMock(return_value=task)):
            with mock.patch(GET_TASK_STATUS_TASK_COMMAND_DISPATCHER, MagicMock(return_value=dispatcher)):
                with mock.patch(GET_TASK_STATUS_EXTRACT_FAILED_NODES, mock_extract_nodes):
                    with mock.patch(GET_TASK_STATUS_FAILED_NODES_INFO, mock_get_failed_nodes_info):
                        response = self.client.get(
                            path=self.url().format(task_id="3", project_id=TEST_PROJECT_ID),
                            data={"with_failed_node_info": "true"},
                        )

        data = json.loads(response.content)
        self.assertTrue(data["result"], msg=data)
        self.assertEqual(data["data"]["name"], task.name)
        self.assertEqual(data["data"]["failed_node_info"], mock_failed_info)
        mock_get_failed_nodes_info.assert_called_once_with("root_pipeline_1", ["node_1"])

    @mock.patch(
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
    def test_get_task_status__empty_children_does_not_read_snapshot(self):
        for task_id, status_data in (
            ("4", {"state": "CREATED", "children": {}}),
            ("5", {"state": "EXPIRED"}),
        ):
            with self.subTest(state=status_data["state"]):
                task = MagicMock()
                task.name = "no_children_task"
                task.pipeline_instance = MagicMock(spec=[])
                dispatcher = MagicMock()
                dispatcher.get_task_status = MagicMock(
                    return_value={"result": True, "code": 0, "data": dict(status_data), "message": ""}
                )
                with mock.patch(TASKINSTANCE_GET, MagicMock(return_value=task)):
                    with mock.patch(GET_TASK_STATUS_TASK_COMMAND_DISPATCHER, MagicMock(return_value=dispatcher)):
                        response = self.client.get(
                            path=self.url().format(task_id=task_id, project_id=TEST_PROJECT_ID),
                            data={"with_failed_node_info": "true"},
                        )

                data = json.loads(response.content)
                self.assertTrue(data["result"], msg=data)
                self.assertEqual(data["data"]["state"], status_data["state"])
                self.assertEqual(data["data"]["name"], task.name)
                self.assertEqual(data["data"]["failed_node_info"], {})

    @mock.patch(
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
    def test_get_task_status__missing_execution_snapshot_skips_node_name(self):
        task = MagicMock()
        task.name = "missing_snapshot_task"
        pipeline_instance = MagicMock()
        pipeline_instance.execution_snapshot_id = None
        type(pipeline_instance).execution_data = mock.PropertyMock(side_effect=AttributeError("missing snapshot"))
        task.pipeline_instance = pipeline_instance
        dispatcher = MagicMock()
        dispatcher.get_task_status = MagicMock(
            return_value={
                "result": True,
                "code": 0,
                "data": {"id": "root_missing", "state": "RUNNING", "children": {"node_1": {"state": "RUNNING"}}},
                "message": "",
            }
        )

        with mock.patch(TASKINSTANCE_GET, MagicMock(return_value=task)):
            with mock.patch(GET_TASK_STATUS_TASK_COMMAND_DISPATCHER, MagicMock(return_value=dispatcher)):
                response = self.client.get(path=self.url().format(task_id="6", project_id=TEST_PROJECT_ID))

        data = json.loads(response.content)
        self.assertTrue(data["result"], msg=data)
        self.assertEqual(data["data"]["name"], task.name)
        self.assertEqual(data["data"]["children"]["node_1"], {"state": "RUNNING"})

    @mock.patch(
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
    def test_get_task_status__adds_node_name_when_snapshot_exists(self):
        task = MagicMock()
        task.name = "ready_snapshot_task"
        task.pipeline_instance.execution_snapshot_id = 100
        task.pipeline_instance.execution_data = {"activities": {"node_1": {"name": "step_1"}}}
        dispatcher = MagicMock()
        dispatcher.get_task_status = MagicMock(
            return_value={
                "result": True,
                "code": 0,
                "data": {"id": "root_ready", "state": "FINISHED", "children": {"node_1": {"state": "FINISHED"}}},
                "message": "",
            }
        )

        with mock.patch(TASKINSTANCE_GET, MagicMock(return_value=task)):
            with mock.patch(GET_TASK_STATUS_TASK_COMMAND_DISPATCHER, MagicMock(return_value=dispatcher)):
                response = self.client.get(path=self.url().format(task_id="7", project_id=TEST_PROJECT_ID))

        data = json.loads(response.content)
        self.assertTrue(data["result"], msg=data)
        self.assertEqual(data["data"]["name"], task.name)
        self.assertEqual(data["data"]["children"]["node_1"], {"state": "FINISHED", "name": "step_1"})

    @override("Asia/Shanghai")
    def test_get_task_status__finish_time_fallback(self):
        task = MagicMock()
        task.name = "task_name"
        task.finish_time = datetime(2024, 1, 1, 2, 10, 0, 900000, tzinfo=timezone.utc)
        project = MockProject(project_id=TEST_PROJECT_ID, bk_biz_id=TEST_BIZ_CC_ID, from_cmdb=True)
        dispatcher = MagicMock()
        cases = [
            # state, subprocess_id, engine_finish, expected_finish, expected_elapsed
            ("REVOKED", None, None, "2024-01-01 10:10:00 +0800", 600),
            ("REVOKED", None, "2024-01-01 10:30:00 +0800", "2024-01-01 10:30:00 +0800", 1800),
            ("RUNNING", None, None, None, 1800),
            ("REVOKED", TEST_SUBPROCESS_ID, None, None, 1800),
            ("CREATED", TEST_SUBPROCESS_ID, None, None, 0),
        ]
        for task_id, (state, subprocess_id, engine_finish, expected_finish, expected_elapsed) in enumerate(cases, 101):
            with self.subTest(state=state, subprocess_id=subprocess_id, engine_finish=engine_finish):
                status = {
                    "state": state,
                    "start_time": None if state == "CREATED" else "2024-01-01 10:00:00 +0800",
                    "finish_time": engine_finish,
                    "elapsed_time": 0 if state == "CREATED" else 1800,
                }
                dispatcher.get_task_status.return_value = {"result": True, "code": 0, "data": status, "message": ""}
                with mock.patch(PROJECT_GET, return_value=project), mock.patch(
                    TASKINSTANCE_GET, return_value=task
                ), mock.patch(GET_TASK_STATUS_TASK_COMMAND_DISPATCHER, return_value=dispatcher):
                    response = self.client.get(
                        path=self.url().format(task_id=task_id, project_id=TEST_PROJECT_ID),
                        data={"subprocess_id": subprocess_id} if subprocess_id else {},
                    )
                data = json.loads(response.content)
                self.assertTrue(data["result"], msg=data)
                self.assertEqual(data["data"]["finish_time"], expected_finish)
                self.assertEqual(data["data"]["elapsed_time"], expected_elapsed)

    def test_get_task_status__raise(self):
        task = MockTaskFlowInstance(get_status_raise=Exception())

        with mock.patch(TASKINSTANCE_GET, MagicMock(return_value=task)):
            response = self.client.get(path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID))

            data = json.loads(response.content)
            self.assertFalse(data["result"])
            self.assertTrue("message" in data)
