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

import copy

import ujson as json

from gcloud.tests.mock import *  # noqa
from gcloud.tests.mock_settings import *  # noqa
from gcloud.utils.dates import format_datetime

from .utils import COMPACT_REQUESTS, APITest

TEST_PROJECT_ID = "123"
TEST_PROJECT_NAME = "biz name"
TEST_BIZ_CC_ID = "123"
TEST_TEMPLATE_ID = "1"


class GetCommonTemplateInfoAPITest(APITest):
    def url(self):
        return "/apigw/get_common_template_info/{template_id}/"

    def test_get_common_template_info(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")
        tmpl = MockCommonTemplate(id=TEST_TEMPLATE_ID, pipeline_template=pt1, tenant_id="system")

        with mock.patch(
            COMMONTEMPLATE_TENANT_FILTER,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            pipeline_tree = copy.deepcopy(tmpl.pipeline_tree)
            pipeline_tree.pop("line")
            pipeline_tree.pop("location")
            assert_data = {
                "id": tmpl.id,
                "name": tmpl.pipeline_template.name,
                "creator": tmpl.pipeline_template.creator,
                "create_time": format_datetime(tmpl.pipeline_template.create_time),
                "editor": tmpl.pipeline_template.editor,
                "edit_time": format_datetime(tmpl.pipeline_template.edit_time),
                "category": tmpl.category,
                "pipeline_tree": pipeline_tree,
                "description": tmpl.pipeline_template.description,
            }

            response = self.client.get(path=self.url().format(template_id=TEST_TEMPLATE_ID))

            self.assertEqual(response.status_code, 200)

            data = json.loads(response.content)

            self.assertTrue(data["result"], msg=data)
            self.assertEqual(assert_data, data["data"])

    def test_compact_constants_are_opt_in(self):
        tmpl = MockCommonTemplate(
            id=TEST_TEMPLATE_ID, pipeline_template=MockPipelineTemplate(id=1, name="pt1"), tenant_id="system"
        )
        url = self.url().format(template_id=TEST_TEMPLATE_ID)
        with mock.patch(COMMONTEMPLATE_TENANT_FILTER, return_value=MockQuerySet(get_result=tmpl)), mock.patch(
            "gcloud.apigw.views.get_common_template_info.process_pipeline_constants", return_value=["input"]
        ):
            for mcp, headers in COMPACT_REQUESTS:
                with self.subTest(mcp=mcp), mock.patch("gcloud.apigw.decorators.is_mcp_request", return_value=mcp):
                    default = self.client.get(url, **headers).json()["data"]
                    self.assertNotIn("template_constants", default)
                    self.assertNotIn("pipeline_tree", default)
                    data = self.client.get(url, {"include_constants": "true"}, **headers).json()["data"]
                    self.assertEqual(data["template_constants"], ["input"])
                    self.assertNotIn("pipeline_tree", data)
