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
from gcloud.common_template.models import CommonTemplate
from gcloud.iam_auth.conf import ACTION_RESOURCE_TYPES, COMMON_FLOW_ACTIONS, FLOW_ACTIONS, IAMMeta
from gcloud.tests.mock import *  # noqa
from gcloud.tests.mock_settings import *  # noqa
from gcloud.utils.dates import format_datetime

from .utils import COMPACT_REQUESTS, TEST_USERNAME, APITest

MOCK_GET_FLOW_ALLOWED_ACTIONS = "gcloud.apigw.views.get_template_list.get_flow_allowed_actions_for_user"
MOCK_GET_COMMON_FLOW_ALLOWED_ACTIONS = (
    "gcloud.apigw.views.get_template_list.get_common_flow_allowed_actions_for_user_and_project"
)


TEST_PROJECT_ID = "123"
TEST_PROJECT_NAME = "biz name"
TEST_BIZ_CC_ID = "123"
TEST_APP_CODE = "test_code"
TEST_TASK_LIST = [{"id": "1"}, {"id": "2"}]
TEST_TASK_ID_LIST = [1, 2]
TEST_ALLOWED_ACTIONS = {
    "1": {"TEST_ACTION": True},
    "2": {"TEST_ACTION": True},
}


class GetTemplateListAPITest(APITest):
    def test_action_lists_match_template_resources(self):
        self.assertEqual(ACTION_RESOURCE_TYPES[IAMMeta.FLOW_CREATE_ACTION], "project")
        self.assertIsNone(ACTION_RESOURCE_TYPES[IAMMeta.COMMON_FLOW_CREATE_ACTION])
        self.assertTrue(
            all(
                ACTION_RESOURCE_TYPES[action] == "flow"
                for action in FLOW_ACTIONS
                if action != IAMMeta.FLOW_CREATE_ACTION
            )
        )
        self.assertTrue(
            all(
                ACTION_RESOURCE_TYPES[action] == "common_flow"
                for action in COMMON_FLOW_ACTIONS
                if action != IAMMeta.COMMON_FLOW_CREATE_ACTION
            )
        )

    def url(self):
        return "/apigw/get_template_list/{project_id}/"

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
    def test_get_template_list__for_project_template(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")
        pt2 = MockPipelineTemplate(id=2, name="pt2")

        task_tmpl1 = MockTaskTemplate(id=1, pipeline_template=pt1)
        task_tmpl2 = MockTaskTemplate(id=2, pipeline_template=pt2)

        task_templates = [task_tmpl1, task_tmpl2]

        with patch(
            TASKTEMPLATE_SELECT_RELATE,
            MagicMock(return_value=MockQuerySet(filter_result=task_templates)),
        ):
            with patch(MOCK_GET_FLOW_ALLOWED_ACTIONS, MagicMock(return_value=TEST_ALLOWED_ACTIONS)) as get_actions:
                assert_data = [
                    {
                        "id": tmpl.id,
                        "name": tmpl.pipeline_template.name,
                        "creator": tmpl.pipeline_template.creator,
                        "create_time": format_datetime(tmpl.pipeline_template.create_time),
                        "editor": tmpl.pipeline_template.editor,
                        "edit_time": format_datetime(tmpl.pipeline_template.edit_time),
                        "category": tmpl.category,
                        "project_id": TEST_PROJECT_ID,
                        "project_name": TEST_PROJECT_NAME,
                        "bk_biz_id": TEST_PROJECT_ID,
                        "bk_biz_name": TEST_PROJECT_NAME,
                        "auth_actions": ["TEST_ACTION"],
                        "description": tmpl.pipeline_template.description,
                    }
                    for tmpl in task_templates
                ]

                response = self.client.get(
                    path=self.url().format(project_id=TEST_PROJECT_ID),
                    HTTP_BK_APP_CODE=TEST_APP_CODE,
                    HTTP_BK_USERNAME=TEST_USERNAME,
                )

                self.assertEqual(response.status_code, 200)
                get_actions.assert_called_once_with(
                    TEST_USERNAME,
                    [action for action in FLOW_ACTIONS if action != IAMMeta.FLOW_CREATE_ACTION],
                    TEST_TASK_ID_LIST,
                    "system",
                )

                data = json.loads(response.content)

                self.assertTrue(data["result"], msg=data)
                self.assertEqual(data["data"], assert_data)
                for mcp, headers in COMPACT_REQUESTS:
                    with self.subTest(mcp=mcp), patch("gcloud.apigw.decorators.is_mcp_request", return_value=mcp):
                        response = self.client.get(
                            self.url().format(project_id=TEST_PROJECT_ID), HTTP_BK_USERNAME=TEST_USERNAME, **headers
                        )
                        templates = response.json()["data"]
                        self.assertEqual([item["id"] for item in templates], [1, 2])
                        for item in templates:
                            self.assertNotIn("auth_actions", item)

            with patch(
                TASKTEMPLATE_SELECT_RELATE,
                MagicMock(return_value=MockQuerySet(filter_result=[])),
            ):
                assert_data = []

                response = self.client.get(
                    path=self.url().format(project_id=TEST_PROJECT_ID),
                    HTTP_BK_APP_CODE=TEST_APP_CODE,
                    HTTP_BK_USERNAME=TEST_USERNAME,
                )

                data = json.loads(response.content)

                self.assertTrue(data["result"], msg=data)
                self.assertEqual(data["data"], assert_data)

    @patch(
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
    def test_get_template_list__for_common_template(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")
        pt2 = MockPipelineTemplate(id=2, name="pt2")

        task_tmpl1 = MagicMock(
            spec=CommonTemplate, id=1, category="test", pipeline_template=pt1, extra_info={"project_scope": ["*"]}
        )
        task_tmpl2 = MagicMock(
            spec=CommonTemplate, id=2, category="test", pipeline_template=pt2, extra_info={"project_scope": ["456"]}
        )
        excluded = MagicMock(spec=CommonTemplate, id=3, extra_info={"project_scope": [TEST_BIZ_CC_ID]})
        unscoped = MagicMock(spec=CommonTemplate, id=4, extra_info={})
        task_templates = [task_tmpl1, task_tmpl2]
        queryset = MockQuerySet(filter_result=task_templates + [excluded, unscoped])
        decisions = {
            "1": {IAMMeta.COMMON_FLOW_VIEW_ACTION: True, IAMMeta.COMMON_FLOW_CREATE_TASK_ACTION: False},
            "2": {IAMMeta.COMMON_FLOW_VIEW_ACTION: True, IAMMeta.COMMON_FLOW_CREATE_TASK_ACTION: False},
        }
        decisions["2"][IAMMeta.PROJECT_VIEW_ACTION] = True
        with patch(COMMONTEMPLATE_TENANT_FILTER, return_value=queryset) as tenant_filter, patch(
            MOCK_GET_COMMON_FLOW_ALLOWED_ACTIONS, return_value=decisions
        ) as get_actions, patch(MOCK_GET_FLOW_ALLOWED_ACTIONS) as get_project_actions:
            assert_data = [
                {
                    "id": tmpl.id,
                    "name": tmpl.pipeline_template.name,
                    "creator": tmpl.pipeline_template.creator,
                    "create_time": format_datetime(tmpl.pipeline_template.create_time),
                    "editor": tmpl.pipeline_template.editor,
                    "edit_time": format_datetime(tmpl.pipeline_template.edit_time),
                    "category": tmpl.category,
                    "project_id": 456,
                    "project_name": TEST_PROJECT_NAME,
                    "bk_biz_id": TEST_PROJECT_ID,
                    "bk_biz_name": TEST_PROJECT_NAME,
                    "auth_actions": [IAMMeta.COMMON_FLOW_VIEW_ACTION],
                    "description": tmpl.pipeline_template.description,
                }
                for tmpl in task_templates
            ]

            response = self.client.get(
                path=self.url().format(project_id=TEST_PROJECT_ID),
                data={"template_source": "common"},
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            self.assertEqual(response.status_code, 200)
            tenant_filter.assert_called_once_with("system")
            queryset.filter.assert_called_once_with(is_deleted=False)
            get_actions.assert_called_once_with(
                TEST_USERNAME,
                [action for action in COMMON_FLOW_ACTIONS if action != IAMMeta.COMMON_FLOW_CREATE_ACTION],
                TEST_TASK_ID_LIST,
                tenant_id="system",
                project_id=456,
            )
            get_project_actions.assert_not_called()
            data = json.loads(response.content)

            self.assertTrue(data["result"], msg=data)
            self.assertEqual(data["data"], assert_data)

        with patch(
            COMMONTEMPLATE_TENANT_FILTER,
            MagicMock(return_value=MockQuerySet(filter_result=[])),
        ), patch(MOCK_GET_COMMON_FLOW_ALLOWED_ACTIONS, MagicMock(return_value={})):
            assert_data = []

            response = self.client.get(
                path=self.url().format(project_id=TEST_PROJECT_ID),
                data={"template_source": "common"},
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)

            self.assertTrue(data["result"], msg=data)
            self.assertEqual(data["data"], assert_data)

    @patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    def test_id_in_rejects_invalid_items_and_accepts_spaces(self, project):
        url = self.url().format(project_id=TEST_PROJECT_ID)
        for source in ("business", "common"):
            for ids in ("abc", "1,2,", "1,,2", "1,   ", "1.5"):
                with self.subTest(source=source, ids=ids):
                    response = self.client.get(url, {"template_source": source, "id_in": ids})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(json.loads(response.content)["code"], err_code.REQUEST_PARAM_INVALID.code)
            response = self.client.get(url, {"template_source": source, "id_in": "1, 2, 3"})
            self.assertTrue(json.loads(response.content)["result"])
