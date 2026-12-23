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
TEST_TASKFLOW_URL = "url"
TEST_DATA = "data"


class GetTaskDetailAPITest(APITest):
    def url(self):
        return "/apigw/get_task_detail/{task_id}/{project_id}/"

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
    def test_get_task_detail__success(self):
        mock_taskflow = MockTaskFlowInstance(get_task_detail_return=TEST_DATA)
        with mock.patch(TASKINSTANCE_GET, MagicMock(return_value=mock_taskflow)):
            assert_data = TEST_DATA
            response = self.client.get(path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID))

            data = json.loads(response.content)

            self.assertTrue(data["result"], msg=data)
            self.assertEqual(data["data"], assert_data)

    @mock.patch(TASKINSTANCE_GET, MagicMock(side_effect=TaskFlowInstance.DoesNotExist()))
    def test_get_task_detail__success__taskflow_does_not_exists(self):
        response = self.client.get(path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID))

        data = json.loads(response.content)

        self.assertFalse(data["result"])
        self.assertTrue("message" in data)

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    def test_cached_detail_still_requires_visible_task(self, get_project):
        task = MockTaskFlowInstance(id=9876, get_task_detail_return=TEST_DATA)
        url = self.url().format(task_id=task.id, project_id=TEST_BIZ_CC_ID)
        with mock.patch(TASKINSTANCE_GET, side_effect=[task, task, TaskFlowInstance.DoesNotExist()]) as get_task:
            for _ in range(2):
                self.assertTrue(json.loads(self.client.get(url).content)["result"])
            task.get_task_detail.assert_called_once()
            data = json.loads(self.client.get(url).content)
            self.assertFalse(data["result"])
            self.assertEqual(data["code"], err_code.CONTENT_NOT_EXIST.code)
            get_task.assert_called_with(
                id=str(task.id),
                project_id=456,
                is_deleted=False,
                pipeline_instance__is_expired=False,
            )

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    def test_compact_detail_does_not_change_cached_response(self, get_project):
        tree = {"activities": {}, "location": [1]}
        task = MockTaskFlowInstance(id=9877, get_task_detail_return={"id": 9877, "pipeline_tree": tree})
        url = self.url().format(task_id=task.id, project_id=TEST_BIZ_CC_ID)
        with mock.patch(TASKINSTANCE_GET, return_value=task):
            compact = self.client.get(url, HTTP_X_BK_SOPS_COMPACT="true").json()
            full = self.client.get(url).json()
            task.get_task_detail.assert_called_once()
            self.assertEqual(compact["data"], {"id": task.id})
            self.assertEqual(full["data"]["pipeline_tree"], tree)
            trimmed = self.client.get(url, {"include_pipeline_tree": "true"}, HTTP_X_BK_SOPS_COMPACT="true")
            self.assertEqual(trimmed.json()["data"]["pipeline_tree"], {"activities": {}})

    @mock.patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    def test_explicit_webhook_history_is_still_filtered_for_mcp(self, get_project):
        task = MockTaskFlowInstance(id=9878, get_task_detail_return={"id": 9878, "pipeline_tree": {}})
        url = self.url().format(task_id=task.id, project_id=TEST_BIZ_CC_ID)
        params = {"include_webhook_history": "true"}
        with mock.patch(TASKINSTANCE_GET, return_value=task), mock.patch(
            "gcloud.apigw.views.get_task_detail.get_webhook_delivery_history_by_delivery_id", return_value=["event"]
        ):
            response = self.client.get(url, params, HTTP_X_BK_SOPS_COMPACT="true")
            self.assertEqual(response.json()["data"], {"id": task.id, "task_webhook_history": ["event"]})
            with mock.patch("gcloud.apigw.decorators.is_mcp_request", return_value=True):
                response = self.client.get(url, params, HTTP_X_BK_SOPS_COMPACT="true")
                self.assertEqual(response.json()["data"], {"id": task.id})
