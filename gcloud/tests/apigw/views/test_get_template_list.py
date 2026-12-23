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
from iam import IAM, Resource
from iam.exceptions import AuthAPIError

from gcloud.common_template.models import CommonTemplate
from gcloud.iam_auth.conf import COMMON_FLOW_ACTIONS, IAMMeta
from gcloud.iam_auth.utils import get_common_flow_allowed_actions_for_user_and_project
from gcloud.tests.mock import *  # noqa
from gcloud.tests.mock_settings import *  # noqa
from gcloud.utils.dates import format_datetime

from .utils import TEST_USERNAME, APITest

MOCK_GET_COMMON_FLOW_ALLOWED_ACTIONS = (
    "gcloud.apigw.views.get_template_list.get_common_flow_allowed_actions_for_user_and_project"
)
MOCK_GET_FLOW_ALLOWED_ACTIONS = "gcloud.apigw.views.get_template_list.get_flow_allowed_actions_for_user"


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
            with patch(MOCK_GET_FLOW_ALLOWED_ACTIONS, MagicMock(return_value=TEST_ALLOWED_ACTIONS)):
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

                data = json.loads(response.content)

                self.assertTrue(data["result"], msg=data)
                self.assertEqual(data["data"], assert_data)
                for mcp, headers in [(True, {}), (False, {"HTTP_X_BK_SOPS_COMPACT": "true"})]:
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
        with patch(COMMONTEMPLATE_SELECT_RELATE, return_value=queryset), patch(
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
            queryset.filter.assert_called_once_with(is_deleted=False)
            get_actions.assert_called_once_with(
                TEST_USERNAME,
                [action for action in COMMON_FLOW_ACTIONS if action != IAMMeta.COMMON_FLOW_CREATE_ACTION],
                TEST_TASK_ID_LIST,
                project_id=456,
            )
            get_project_actions.assert_not_called()
            data = json.loads(response.content)

            self.assertTrue(data["result"], msg=data)
            self.assertEqual(data["data"], assert_data)

        with patch(
            COMMONTEMPLATE_SELECT_RELATE,
            MagicMock(return_value=MockQuerySet(filter_result=[])),
        ):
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

    @patch("gcloud.iam_auth.utils.get_iam_client")
    @patch("gcloud.iam_auth.utils.get_common_flow_allowed_actions_for_user", return_value={})
    def test_common_create_actions_check_template_and_project_together(self, instance_actions, client):
        actions = [IAMMeta.COMMON_FLOW_CREATE_TASK_ACTION, IAMMeta.COMMON_FLOW_CREATE_PERIODIC_TASK_ACTION]
        check = client.return_value.is_allowed_with_policy_cache
        check.side_effect = [True, False]
        result = get_common_flow_allowed_actions_for_user_and_project(TEST_USERNAME, actions, [42], 456)
        self.assertEqual(result, {"42": {IAMMeta.COMMON_FLOW_CREATE_TASK_ACTION: True}})
        self.assertEqual(check.call_count, 2)
        for call, action in zip(check.call_args_list, actions):
            request = call[0][0]
            self.assertEqual(request.action.id, action)
            self.assertEqual([(r.type, r.id) for r in request.resources], [("common_flow", "42"), ("project", "456")])

    @patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    def test_common_list_with_empty_iam_policies(self, get_project):
        # 只替换 IAM 的网络调用，保留 SDK 对批量资源和空策略的实际处理。
        sdk = IAM("test", "test", "http://localhost", "http://localhost")
        templates = [
            MagicMock(
                spec=CommonTemplate,
                id=tid,
                category="test",
                pipeline_template=MockPipelineTemplate(id=tid),
                extra_info={"project_scope": ["*"]},
            )
            for tid in (41, 42)
        ]
        resources = [[Resource(IAMMeta.SYSTEM_ID, IAMMeta.COMMON_FLOW_RESOURCE, str(t.id), {})] for t in templates]
        with patch(COMMONTEMPLATE_SELECT_RELATE, return_value=MockQuerySet(filter_result=templates)), patch(
            "gcloud.iam_auth.utils.get_iam_client", return_value=sdk
        ), patch(
            "gcloud.iam_auth.utils.res_factory.resources_list_for_common_flows", return_value=resources
        ), patch.object(
            sdk._client, "policy_query", return_value=(True, "", None)
        ), patch.object(
            sdk._client, "policy_query_by_actions"
        ) as query:
            for policies in ([], None, [{"action": {"id": IAMMeta.COMMON_FLOW_VIEW_ACTION}, "condition": None}]):
                with self.subTest(policies=policies):
                    query.return_value = (True, "", policies)
                    response = self.client.get(
                        self.url().format(project_id=TEST_BIZ_CC_ID),
                        {"template_source": "common"},
                        HTTP_BK_USERNAME="empty_policy_user",
                    )
                    self.assertEqual(response.status_code, 200)
                    data = json.loads(response.content)
                    self.assertTrue(data["result"])
                    self.assertEqual([(row["id"], row["auth_actions"]) for row in data["data"]], [(41, []), (42, [])])
            self.assertEqual(query.call_count, 3)

    def test_common_list_sdk_preserves_grants_and_iam_errors(self):
        sdk = IAM("test", "test", "http://localhost", "http://localhost")
        view = IAMMeta.COMMON_FLOW_VIEW_ACTION
        create = IAMMeta.COMMON_FLOW_CREATE_TASK_ACTION
        resources = [[Resource(IAMMeta.SYSTEM_ID, IAMMeta.COMMON_FLOW_RESOURCE, str(tid), {})] for tid in (41, 42)]
        with patch("gcloud.iam_auth.utils.get_iam_client", return_value=sdk), patch(
            "gcloud.iam_auth.utils.res_factory.resources_list_for_common_flows", return_value=resources
        ), patch.object(sdk._client, "policy_query_by_actions") as query, patch.object(
            sdk._client, "policy_query"
        ) as pair:
            query.return_value = (
                True,
                "",
                [
                    {
                        "action": {"id": view},
                        "condition": {
                            "op": "eq",
                            "field": "common_flow.id",
                            "value": "41",
                        },
                    }
                ],
            )
            result = get_common_flow_allowed_actions_for_user_and_project("viewer", [view], [41, 42], 456)
            self.assertEqual(result, {"41": {view: True}, "42": {view: False}})
            query.return_value = (False, "IAM unavailable", None)
            with self.assertRaises(AuthAPIError):
                get_common_flow_allowed_actions_for_user_and_project("viewer", [view], [41, 42], 456)
            query.return_value = (True, "", [])
            pair.return_value = (True, "", {"op": "eq", "field": "common_flow.id", "value": "42"})
            result = get_common_flow_allowed_actions_for_user_and_project("creator", [view, create], [41, 42], 456)
            self.assertEqual(result, {"41": {view: False}, "42": {view: False, create: True}})
            pair.return_value = (False, "IAM unavailable", None)
            with self.assertRaises(AuthAPIError):
                get_common_flow_allowed_actions_for_user_and_project("viewer", [view, create], [41, 42], 456)
