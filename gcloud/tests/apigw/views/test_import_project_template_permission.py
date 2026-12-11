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
from unittest import TestCase, mock

from django.test import override_settings

from gcloud import err_code
from gcloud.apigw.views.import_project_template import _check_import_permission
from gcloud.iam_auth import IAMMeta

VIEW_MODULE = "gcloud.apigw.views.import_project_template"
TENANT_ID = "default"
PROJECT_ID = 42


def _request(is_trust=False, allow_limited_apis=False):
    return SimpleNamespace(
        is_trust=is_trust,
        allow_limited_apis=allow_limited_apis,
        user=SimpleNamespace(username="tester", tenant_id=TENANT_ID),
        project=SimpleNamespace(id=PROJECT_ID),
    )


class CheckImportPermissionTestCase(TestCase):
    """SOPS-14：非信任应用调用导入模板接口时必须校验 FLOW_CREATE，
    历史上这段校验只在 allow_limited_apis 为真时执行，非 ieod 部署可以零鉴权导入。"""

    @override_settings(OPEN_VER="open")
    @mock.patch(f"{VIEW_MODULE}.res_factory.resources_for_project", return_value=["project-42"])
    @mock.patch(f"{VIEW_MODULE}.get_iam_client")
    def test_non_ieod_non_trust_without_flow_create_is_rejected(self, mocked_get_iam_client, mocked_resources):
        mocked_get_iam_client.return_value.is_allowed.return_value = False

        result = _check_import_permission(_request())

        self.assertFalse(result["result"])
        self.assertEqual(result["code"], err_code.REQUEST_FORBIDDEN_INVALID.code)
        mocked_resources.assert_called_once_with(PROJECT_ID, TENANT_ID)
        iam_request = mocked_get_iam_client.return_value.is_allowed.call_args[0][0]
        self.assertEqual(iam_request.action.id, IAMMeta.FLOW_CREATE_ACTION)
        self.assertEqual(iam_request.resources, ["project-42"])

    @override_settings(OPEN_VER="open")
    @mock.patch(f"{VIEW_MODULE}.res_factory.resources_for_project", return_value=["project-42"])
    @mock.patch(f"{VIEW_MODULE}.get_iam_client")
    def test_non_ieod_non_trust_with_flow_create_is_allowed(self, mocked_get_iam_client, mocked_resources):
        mocked_get_iam_client.return_value.is_allowed.return_value = True

        self.assertIsNone(_check_import_permission(_request()))

    @override_settings(OPEN_VER="ieod")
    @mock.patch(f"{VIEW_MODULE}.res_factory.resources_for_project", return_value=["project-42"])
    @mock.patch(f"{VIEW_MODULE}.get_iam_client")
    def test_ieod_non_trust_app_outside_limited_list_is_rejected(self, mocked_get_iam_client, mocked_resources):
        result = _check_import_permission(_request())

        self.assertFalse(result["result"])
        mocked_get_iam_client.assert_not_called()
        mocked_resources.assert_not_called()

    @override_settings(OPEN_VER="open")
    @mock.patch(f"{VIEW_MODULE}.res_factory.resources_for_project", return_value=["project-42"])
    @mock.patch(f"{VIEW_MODULE}.get_iam_client")
    def test_trust_app_skips_iam(self, mocked_get_iam_client, mocked_resources):
        self.assertIsNone(_check_import_permission(_request(is_trust=True)))

        mocked_get_iam_client.assert_not_called()
        mocked_resources.assert_not_called()
