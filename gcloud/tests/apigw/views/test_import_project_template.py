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
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings

from gcloud import err_code
from gcloud.apigw.views.import_project_template import _check_import_permission


def _request(is_trust=False, allow_limited_apis=False, username="alice", tenant_id="tenant-a", project_id=1):
    return SimpleNamespace(
        is_trust=is_trust,
        allow_limited_apis=allow_limited_apis,
        user=SimpleNamespace(username=username, tenant_id=tenant_id),
        project=SimpleNamespace(id=project_id),
    )


class ImportProjectTemplatePermissionTestCase(SimpleTestCase):
    @override_settings(OPEN_VER="ieod")
    @patch("gcloud.apigw.views.import_project_template.get_iam_client")
    def test_ieod_rejects_non_trust_non_limited_app(self, mock_get_iam):
        result = _check_import_permission(_request(is_trust=False, allow_limited_apis=False))
        self.assertFalse(result["result"])
        self.assertEqual(result["code"], err_code.REQUEST_FORBIDDEN_INVALID.code)
        mock_get_iam.assert_not_called()

    @override_settings(OPEN_VER="community")
    @patch("gcloud.apigw.views.import_project_template.res_factory.resources_for_project", return_value=["proj"])
    @patch("gcloud.apigw.views.import_project_template.get_iam_client")
    def test_community_requires_flow_create_for_non_trust_app(self, mock_get_iam, _mock_res):
        mock_iam = MagicMock()
        mock_iam.is_allowed.return_value = False
        mock_get_iam.return_value = mock_iam

        denied = _check_import_permission(_request(is_trust=False, allow_limited_apis=False))
        self.assertFalse(denied["result"])
        self.assertEqual(denied["code"], err_code.REQUEST_FORBIDDEN_INVALID.code)

        mock_iam.is_allowed.return_value = True
        allowed = _check_import_permission(_request(is_trust=False, allow_limited_apis=False))
        self.assertIsNone(allowed)

    @override_settings(OPEN_VER="community")
    @patch("gcloud.apigw.views.import_project_template.get_iam_client")
    def test_trust_app_skips_iam_check(self, mock_get_iam):
        self.assertIsNone(_check_import_permission(_request(is_trust=True, allow_limited_apis=False)))
        mock_get_iam.assert_not_called()
