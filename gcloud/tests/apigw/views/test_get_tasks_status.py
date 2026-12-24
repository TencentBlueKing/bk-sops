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
from pipeline.models import PipelineInstance

from gcloud import err_code
from gcloud.tests.mock import *  # noqa
from gcloud.tests.mock_settings import *  # noqa
from gcloud.utils.dates import format_datetime

from .utils import APITest

TEST_PROJECT_ID = "123"
TEST_PROJECT_NAME = "biz name"
TEST_BIZ_CC_ID = "123"
DISPATCHER_RETURN = {"result": True, "code": 0, "data": {"children": {}}, "message": ""}

GET_TASK_STATUS_TASK_COMMAND_DISPATCHER = "gcloud.apigw.views.get_tasks_status.TaskCommandDispatcher"


class GetTasksStatusAPITest(APITest):
    def url(self):
        return "/apigw/get_tasks_status/{project_id}/"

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
    def test_get_tasks_status__success_with_children_status(self):
        task = MockTaskFlowInstance(get_status_return={"children": {}})
        task.name = "task_name"
        dispatcher = MagicMock()
        dispatcher.get_task_status = MagicMock(return_value=DISPATCHER_RETURN)

        with patch(GET_TASK_STATUS_TASK_COMMAND_DISPATCHER, MagicMock(return_value=dispatcher)):
            with patch(TASKFLOW_OBJECTS_FILTER, MagicMock(return_value=[task])):
                response = self.client.post(
                    path=self.url().format(project_id=TEST_PROJECT_ID),
                    data=json.dumps({"task_id_list": [1, 2, 3], "include_children_status": True}),
                    content_type="application/json",
                )

                data = json.loads(response.content)

                self.assertTrue(data["result"])
                self.assertEqual(data["code"], err_code.SUCCESS.code)
                self.assertEqual(
                    data["data"],
                    [
                        {
                            "id": task.id,
                            "name": task.name,
                            "status": {"children": {}, "name": task.name},
                            "flow_type": task.flow_type,
                            "current_flow": task.current_flow,
                            "is_deleted": task.is_deleted,
                            "create_time": format_datetime(task.create_time),
                            "start_time": format_datetime(task.start_time),
                            "finish_time": format_datetime(task.finish_time),
                            "url": task.url,
                        }
                    ],
                )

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
    def test_get_tasks_status__success_without_children_status(self):
        task = MockTaskFlowInstance(get_status_return={"children": "children"})
        dispatcher = MagicMock()
        dispatcher.get_task_status = MagicMock(return_value=DISPATCHER_RETURN)

        with patch(GET_TASK_STATUS_TASK_COMMAND_DISPATCHER, MagicMock(return_value=dispatcher)):
            with patch(TASKFLOW_OBJECTS_FILTER, MagicMock(return_value=[task])):
                response = self.client.post(
                    path=self.url().format(project_id=TEST_PROJECT_ID),
                    data=json.dumps({"task_id_list": [1, 2, 3]}),
                    content_type="application/json",
                )

                data = json.loads(response.content)

                self.assertTrue(data["result"])
                self.assertEqual(data["code"], err_code.SUCCESS.code)
                self.assertEqual(
                    data["data"],
                    [
                        {
                            "id": task.id,
                            "name": task.name,
                            "status": {"name": "name"},
                            "flow_type": task.flow_type,
                            "current_flow": task.current_flow,
                            "is_deleted": task.is_deleted,
                            "create_time": format_datetime(task.create_time),
                            "start_time": format_datetime(task.start_time),
                            "finish_time": format_datetime(task.finish_time),
                            "url": task.url,
                        }
                    ],
                )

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
    def test_get_tasks_status__invalid_json(self):
        task = MockTaskFlowInstance()

        with patch(TASKFLOW_OBJECTS_FILTER, MagicMock(return_value=[task])):
            response = self.client.post(
                path=self.url().format(project_id=TEST_PROJECT_ID),
                data="invalid json",
                content_type="application/json",
            )

            data = json.loads(response.content)

            self.assertFalse(data["result"])
            self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code)
            self.assertTrue("message" in data)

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
    def test_get_tasks_status__invalid_task_id_list(self):
        task = MockTaskFlowInstance()

        with patch(TASKFLOW_OBJECTS_FILTER, MagicMock(return_value=[task])):
            response = self.client.post(
                path=self.url().format(project_id=TEST_PROJECT_ID),
                data=json.dumps({"task_id_list": "not a list"}),
                content_type="application/json",
            )

            data = json.loads(response.content)

            self.assertFalse(data["result"])
            self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code)
            self.assertTrue("message" in data)

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=TEST_PROJECT_ID, bk_biz_id=TEST_BIZ_CC_ID))
    @mock.patch(TASKFLOW_OBJECTS_FILTER)
    @mock.patch(GET_TASK_STATUS_TASK_COMMAND_DISPATCHER)
    def test_missing_execution_snapshot_keeps_batch_status(self, dispatcher, tasks, get_project):
        missing = MockTaskFlowInstance(id=11, pipeline_instance=PipelineInstance())
        ready = MockTaskFlowInstance(id=12)
        ready.pipeline_instance.execution_data = {"activities": {"node": {"name": "step"}}}
        tasks.return_value = [missing, ready]
        dispatcher.return_value.get_task_status.side_effect = [
            {"result": True, "data": {"children": {"node": {"state": "RUNNING"}}}},
            {"result": True, "data": {"children": {"node": {"state": "FINISHED"}}}},
        ]
        response = self.client.post(
            self.url().format(project_id=TEST_PROJECT_ID),
            data=json.dumps({"task_id_list": [11, 12], "include_children_status": True}),
            content_type="application/json",
        )
        result = json.loads(response.content)
        self.assertTrue(result["result"])
        self.assertEqual([task["id"] for task in result["data"]], [11, 12])
        first, second = [task["status"]["children"]["node"] for task in result["data"]]
        self.assertEqual(first, {"state": "RUNNING"})
        self.assertEqual(second, {"state": "FINISHED", "name": "step"})

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=TEST_PROJECT_ID, bk_biz_id=TEST_BIZ_CC_ID))
    @mock.patch(TASKFLOW_OBJECTS_FILTER)
    @mock.patch(GET_TASK_STATUS_TASK_COMMAND_DISPATCHER)
    def test_status_without_children_does_not_read_snapshot(self, dispatcher, tasks, get_project):
        task = MockTaskFlowInstance(id=13, pipeline_instance=MagicMock(spec=[]))
        tasks.return_value = [task]
        for include, children in ((False, {"node": {}}), (True, {})):
            with self.subTest(include=include):
                dispatcher.return_value.get_task_status.return_value = {"result": True, "data": {"children": children}}
                response = self.client.post(
                    self.url().format(project_id=TEST_PROJECT_ID),
                    data=json.dumps({"task_id_list": [13], "include_children_status": include}),
                    content_type="application/json",
                )
                status = json.loads(response.content)["data"][0]["status"]
                self.assertEqual(status, {"name": task.name, "children": {}} if include else {"name": task.name})

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=TEST_PROJECT_ID, bk_biz_id=TEST_BIZ_CC_ID))
    @mock.patch(TASKFLOW_OBJECTS_FILTER)
    def test_created_tasks_keep_separate_names_and_children(self, tasks, get_project):
        tasks.return_value = [
            MockTaskFlowInstance(id=14, name="first", engine_ver=1, pipeline_instance=PipelineInstance()),
            MockTaskFlowInstance(id=15, name="second", engine_ver=2, pipeline_instance=PipelineInstance()),
        ]
        for include in (False, True):
            with self.subTest(include=include):
                response = self.client.post(
                    self.url().format(project_id=TEST_PROJECT_ID),
                    data=json.dumps({"task_id_list": [14, 15], "include_children_status": include}),
                    content_type="application/json",
                )
                statuses = [item["status"] for item in response.json()["data"]]
                self.assertEqual([status["name"] for status in statuses], ["first", "second"])
                for status in statuses:
                    self.assertEqual(status["state"], "CREATED")
                    if include:
                        self.assertEqual(status["children"], {})
                    else:
                        self.assertNotIn("children", status)
