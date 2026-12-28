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

from types import SimpleNamespace

import ujson as json
from django.db import IntegrityError
from pipeline.models import PipelineTemplate, TemplateScheme
from rest_framework.exceptions import ValidationError

from gcloud import err_code
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.template_base.apis.drf.viewsets.template_scheme import TemplateSchemeViewSet
from gcloud.tests.mock import *  # noqa
from gcloud.tests.mock_settings import *  # noqa
from gcloud.tests.taskflow3.test_execution_scope_validation import _build_two_node_tree

from .utils import TEST_APP_CODE, TEST_USERNAME, APITest

TEST_PROJECT_ID = "123"
TEST_PROJECT_NAME = "biz name"
TEST_BIZ_CC_ID = "2"
TEST_TEMPLATE_ID = "96"
TEST_PIPELINE_TEMPLATE_ID = "4"
TEST_SCHEME_NAME = "方案一"
TEST_SCHEME_NODE_ID = "node19fe67fe8e59c75a63b3a639a605d8"
TEST_REQUIRED_NODE_ID = "node_required_id"
TEST_SCHEME_DATA = json.dumps([TEST_SCHEME_NODE_ID])

TEST_PIPELINE_TREE = {
    "activities": {
        TEST_SCHEME_NODE_ID: {"id": TEST_SCHEME_NODE_ID, "optional": True},
        TEST_REQUIRED_NODE_ID: {"id": TEST_REQUIRED_NODE_ID, "optional": False},
    },
    "constants": {},
}

TEMPLATESCHEME_CREATE = "pipeline.models.TemplateScheme.objects.create"


def mock_project():
    return MockProject(
        project_id=TEST_PROJECT_ID,
        name=TEST_PROJECT_NAME,
        bk_biz_id=TEST_BIZ_CC_ID,
        from_cmdb=True,
    )


def mock_template():
    return MockTaskTemplate(
        id=TEST_TEMPLATE_ID,
        pipeline_template=MockPipelineTemplate(id=TEST_PIPELINE_TEMPLATE_ID),
        pipeline_tree=TEST_PIPELINE_TREE,
    )


def build_scheme_mock():
    scheme_mock = MagicMock(
        id=1,
        unique_id=f"p{TEST_PIPELINE_TEMPLATE_ID}-{TEST_SCHEME_NAME}",
        data=TEST_SCHEME_DATA,
    )
    # name 是 MagicMock 的保留参数，需通过属性赋值方式设置
    scheme_mock.name = TEST_SCHEME_NAME
    return scheme_mock


class CreateTemplateSchemeAPITest(APITest):
    def url(self):
        return "/apigw/create_template_scheme/{project_id}/{template_id}/"

    def post(self, payload, content_type="application/json", extra_headers=None):
        headers = {
            "HTTP_BK_APP_CODE": TEST_APP_CODE,
            "HTTP_BK_USERNAME": TEST_USERNAME,
        }
        if extra_headers:
            headers.update(extra_headers)
        return self.client.post(
            path=self.url().format(project_id=TEST_PROJECT_ID, template_id=TEST_TEMPLATE_ID),
            data=payload,
            content_type=content_type,
            **headers,
        )

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock(return_value=mock_template()))
    @mock.patch(TEMPLATESCHEME_CREATE)
    def test_create_template_scheme__success(self, mock_scheme_create):
        mock_scheme_create.return_value = build_scheme_mock()

        response = self.post(json.dumps({"name": TEST_SCHEME_NAME, "data": TEST_SCHEME_DATA}))

        data = json.loads(response.content)
        self.assertTrue(data["result"], msg=data)
        self.assertEqual(data["code"], err_code.SUCCESS.code)
        self.assertEqual(data["message"], "success")
        self.assertEqual(
            data["data"],
            {
                "id": 1,
                "unique_id": f"p{TEST_PIPELINE_TEMPLATE_ID}-{TEST_SCHEME_NAME}",
                "name": TEST_SCHEME_NAME,
                "data": TEST_SCHEME_DATA,
            },
        )
        mock_scheme_create.assert_called_once_with(
            template_id=TEST_PIPELINE_TEMPLATE_ID,
            unique_id=f"p{TEST_PIPELINE_TEMPLATE_ID}-{TEST_SCHEME_NAME}",
            name=TEST_SCHEME_NAME,
            data=TEST_SCHEME_DATA,
        )

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock(return_value=mock_template()))
    @mock.patch(TEMPLATESCHEME_CREATE)
    def test_create_template_scheme__success_with_data_list(self, mock_scheme_create):
        mock_scheme_create.return_value = build_scheme_mock()

        response = self.post(json.dumps({"name": TEST_SCHEME_NAME, "data": [TEST_SCHEME_NODE_ID]}))

        data = json.loads(response.content)
        self.assertTrue(data["result"], msg=data)
        # data 传入列表时，应统一转换为 JSON 字符串后落库
        mock_scheme_create.assert_called_once_with(
            template_id=TEST_PIPELINE_TEMPLATE_ID,
            unique_id=f"p{TEST_PIPELINE_TEMPLATE_ID}-{TEST_SCHEME_NAME}",
            name=TEST_SCHEME_NAME,
            data=TEST_SCHEME_DATA,
        )

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock())
    @mock.patch(TEMPLATESCHEME_CREATE)
    def test_create_template_scheme__invalid_json_body(self, mock_scheme_create):
        response = self.post("not a json")

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code)
        mock_scheme_create.assert_not_called()

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock())
    @mock.patch(TEMPLATESCHEME_CREATE)
    def test_create_template_scheme__non_dict_body(self, mock_scheme_create):
        # 合法 JSON 但非 dict（列表/数字/null/字符串）应返回参数错误，而不是 500
        for payload in ("[]", "123", "null", '"a string"'):
            response = self.post(payload)
            data = json.loads(response.content)
            self.assertFalse(data["result"], msg=(payload, data))
            self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code, msg=(payload, data))
        mock_scheme_create.assert_not_called()

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock())
    @mock.patch(TEMPLATESCHEME_CREATE)
    def test_create_template_scheme__missing_params(self, mock_scheme_create):
        response = self.post(json.dumps({"name": TEST_SCHEME_NAME}))

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code)
        mock_scheme_create.assert_not_called()

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock())
    @mock.patch(TEMPLATESCHEME_CREATE)
    def test_create_template_scheme__invalid_data(self, mock_scheme_create):
        response = self.post(json.dumps({"name": TEST_SCHEME_NAME, "data": {"key": "value"}}))

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code)
        mock_scheme_create.assert_not_called()

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock())
    @mock.patch(TEMPLATESCHEME_CREATE)
    def test_create_template_scheme__empty_data(self, mock_scheme_create):
        response = self.post(json.dumps({"name": TEST_SCHEME_NAME, "data": []}))

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code)
        mock_scheme_create.assert_not_called()

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock(return_value=mock_template()))
    @mock.patch(TEMPLATESCHEME_CREATE)
    def test_create_template_scheme__invalid_node_id_type(self, mock_scheme_create):
        # data 列表中含非字符串元素（数字/null/字典/嵌套列表/空字符串）应返回参数错误，而不是 500
        for invalid_data in ([123], [None], [{}], [[TEST_SCHEME_NODE_ID]], [""]):
            response = self.post(json.dumps({"name": TEST_SCHEME_NAME, "data": invalid_data}))

            data = json.loads(response.content)
            self.assertFalse(data["result"], msg=(invalid_data, data))
            self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code, msg=(invalid_data, data))
            self.assertIn("node id", data["message"], msg=(invalid_data, data))
        mock_scheme_create.assert_not_called()

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock(return_value=mock_template()))
    @mock.patch(TEMPLATESCHEME_CREATE)
    def test_create_template_scheme__mcp_request(self, mock_scheme_create):
        # 作为 MCP 工具被调用时（携带网关 MCP Server ID 请求头），行为与普通 API 调用一致
        mock_scheme_create.return_value = build_scheme_mock()

        response = self.post(
            json.dumps({"name": TEST_SCHEME_NAME, "data": [TEST_SCHEME_NODE_ID]}),
            extra_headers={"HTTP_X_BKAPI_MCP_SERVER_ID": "bk-sops-mcp-server"},
        )

        data = json.loads(response.content)
        self.assertTrue(data["result"], msg=data)
        self.assertEqual(data["code"], err_code.SUCCESS.code)
        self.assertEqual(data["data"]["name"], TEST_SCHEME_NAME)
        mock_scheme_create.assert_called_once_with(
            template_id=TEST_PIPELINE_TEMPLATE_ID,
            unique_id=f"p{TEST_PIPELINE_TEMPLATE_ID}-{TEST_SCHEME_NAME}",
            name=TEST_SCHEME_NAME,
            data=TEST_SCHEME_DATA,
        )

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock(return_value=mock_template()))
    @mock.patch(TEMPLATESCHEME_CREATE)
    def test_create_template_scheme__mcp_request_invalid_data(self, mock_scheme_create):
        # MCP 请求下参数异常也应返回可读的参数错误，而不是 500
        response = self.post(
            json.dumps({"name": TEST_SCHEME_NAME, "data": [123]}),
            extra_headers={"HTTP_X_BKAPI_MCP_SERVER_ID": "bk-sops-mcp-server"},
        )

        data = json.loads(response.content)
        self.assertFalse(data["result"], msg=data)
        self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code)
        self.assertIn("node id", data["message"])
        mock_scheme_create.assert_not_called()

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock(return_value=mock_template()))
    @mock.patch(TEMPLATESCHEME_CREATE)
    def test_create_template_scheme__node_not_exist(self, mock_scheme_create):
        response = self.post(json.dumps({"name": TEST_SCHEME_NAME, "data": ["node_not_exist"]}))

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code)
        self.assertIn("node_not_exist", data["message"])
        mock_scheme_create.assert_not_called()

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock(return_value=mock_template()))
    @mock.patch(TEMPLATESCHEME_CREATE)
    def test_create_template_scheme__node_not_optional(self, mock_scheme_create):
        response = self.post(json.dumps({"name": TEST_SCHEME_NAME, "data": [TEST_REQUIRED_NODE_ID]}))

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code)
        self.assertIn(TEST_REQUIRED_NODE_ID, data["message"])
        mock_scheme_create.assert_not_called()

    @mock.patch(PROJECT_GET, MagicMock(return_value=MockProject(project_id=456, bk_biz_id=TEST_PROJECT_ID)))
    @mock.patch(TASKTEMPLATE_GET, side_effect=TaskTemplate.DoesNotExist)
    @mock.patch(TEMPLATESCHEME_CREATE)
    def test_create_template_scheme__template_outside_project_or_tenant(self, mock_scheme_create, get_template):
        response = self.post(
            json.dumps({"name": TEST_SCHEME_NAME, "data": TEST_SCHEME_DATA}),
            extra_headers={"HTTP_X_BK_TENANT_ID": "tenant-a"},
        )
        get_template.assert_called_once_with(
            id=TEST_TEMPLATE_ID, project_id=456, project__tenant_id="tenant-a", is_deleted=False
        )

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertEqual(data["code"], err_code.CONTENT_NOT_EXIST.code)
        mock_scheme_create.assert_not_called()

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET)
    def test_web_and_tools_share_scheme_names(self, get_template):
        definition = PipelineTemplate.objects.create_model(_build_two_node_tree(), name="flow", creator="tester")
        template = mock_template()
        template.pipeline_template = definition
        get_template.return_value = template
        web = TemplateSchemeViewSet()
        params = {"name": TEST_SCHEME_NAME, "data": TEST_SCHEME_DATA}
        request = SimpleNamespace(scheme_template=template, data=params)
        self.assertEqual(web.create(request).status_code, 201)
        duplicate = self.post(json.dumps(params)).json()
        self.assertFalse(duplicate["result"])
        self.assertEqual(duplicate["code"], err_code.REQUEST_PARAM_INVALID.code)
        self.assertEqual(TemplateScheme.objects.filter(template=definition, name=TEST_SCHEME_NAME).count(), 1)

        params["name"] = "another"
        created = self.post(json.dumps(params)).json()
        self.assertTrue(created["result"], created)
        self.assertEqual(created["data"]["unique_id"], f"p{definition.pk}-another")
        with self.assertRaises(ValidationError):
            web.create(request)

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET)
    def test_legacy_scheme_names_are_local_to_the_definition(self, get_template):
        definition = PipelineTemplate.objects.create_model(_build_two_node_tree(), name="flow", creator="tester")
        other = PipelineTemplate.objects.create_model(_build_two_node_tree(), name="other", creator="tester")
        template = mock_template()
        template.pipeline_template = definition
        get_template.return_value = template
        legacy = TemplateScheme.objects.create(template=definition, unique_id="imported-123", name="old", data="[]")
        duplicate = self.post(json.dumps({"name": "old", "data": TEST_SCHEME_DATA})).json()
        self.assertFalse(duplicate["result"])
        self.assertEqual(duplicate["code"], err_code.REQUEST_PARAM_INVALID.code)
        legacy.refresh_from_db()
        self.assertEqual(legacy.unique_id, "imported-123")

        TemplateScheme.objects.create(template=other, unique_id=f"{TEST_TEMPLATE_ID}-same", name="same", data="[]")
        created = self.post(json.dumps({"name": "same", "data": TEST_SCHEME_DATA})).json()
        self.assertTrue(created["result"], created)
        self.assertEqual(created["data"]["unique_id"], f"p{definition.pk}-same")

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock(return_value=mock_template()))
    @mock.patch(TEMPLATESCHEME_CREATE, side_effect=IntegrityError("duplicate"))
    @mock.patch(TEMPLATESCHEME_FILTER)
    def test_same_name_created_during_insert(self, scheme_filter, create):
        scheme_filter.return_value.exclude.return_value.exists.side_effect = [False, True]
        response = self.post(json.dumps({"name": TEST_SCHEME_NAME, "data": TEST_SCHEME_DATA})).json()
        self.assertFalse(response["result"])
        self.assertEqual(response["code"], err_code.REQUEST_PARAM_INVALID.code)
        create.assert_called_once()

    @mock.patch(PROJECT_GET, MagicMock(return_value=mock_project()))
    @mock.patch(TASKTEMPLATE_GET, MagicMock(return_value=mock_template()))
    @mock.patch(
        TEMPLATESCHEME_CREATE,
        MagicMock(side_effect=Exception("UNIQUE constraint failed: raw internal detail")),
    )
    def test_create_template_scheme__create_failed(self):
        response = self.post(json.dumps({"name": TEST_SCHEME_NAME, "data": TEST_SCHEME_DATA}))

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertEqual(data["code"], err_code.UNKNOWN_ERROR.code)
        # 不应把底层原始异常信息透出给调用方
        self.assertEqual(data["message"], "create scheme failed")
        self.assertNotIn("raw internal detail", data["message"])
