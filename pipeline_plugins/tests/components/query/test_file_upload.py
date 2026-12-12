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

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import RequestFactory, TestCase

from gcloud.core.models import Project
from gcloud.iam_auth.exceptions import AuthFailedException
from pipeline_plugins.components.query.sites.open.file_upload import get_repo_temporary_upload_url


class GetRepoTemporaryUploadUrlTestCase(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.project = Project.objects.create(
            name="demo_project",
            creator="alice",
            bk_biz_id=1001,
            tenant_id="tenant_a",
        )
        self.other_tenant_project = Project.objects.create(
            name="other_project",
            creator="bob",
            bk_biz_id=1002,
            tenant_id="tenant_b",
        )

    def _make_request(self, params, *, username="alice", tenant_id="tenant_a"):
        request = self.factory.get("/get_repo_temporary_upload_url/", params)
        request.user = SimpleNamespace(username=username, tenant_id=tenant_id)
        return request

    def test_rejects_missing_or_invalid_params(self):
        invalid_cases = [
            {},
            {"bk_biz_id": "1001"},
            {"name": "demo.txt"},
            {"bk_biz_id": "not-an-int", "name": "demo.txt"},
            {"bk_biz_id": "1001", "name": "   "},
            {"bk_biz_id": "1001", "name": "demo.txt", "shims": ""},
            {"bk_biz_id": "1001", "name": "demo.txt", "shims": "../other"},
            {"bk_biz_id": "1001", "name": "demo.txt", "shims": "nested/path"},
            {"bk_biz_id": "1001", "name": "demo.txt", "shims": "dot.name"},
            {"bk_biz_id": "1001", "name": "demo.txt", "shims": "bad\\path"},
        ]
        for params in invalid_cases:
            with self.subTest(params=params):
                response = get_repo_temporary_upload_url(self._make_request(params))
                self.assertEqual(response.status_code, 400)
                self.assertFalse(json.loads(response.content)["result"])

    def test_rejects_unknown_or_cross_tenant_project(self):
        for bk_biz_id in ("9999", "1002"):
            with self.subTest(bk_biz_id=bk_biz_id):
                request = self._make_request({"bk_biz_id": bk_biz_id, "name": "demo.txt"})
                response = get_repo_temporary_upload_url(request)
                self.assertEqual(response.status_code, 404)
                self.assertFalse(json.loads(response.content)["result"])

    @patch("pipeline_plugins.components.query.sites.open.file_upload.res_factory.resources_for_project")
    @patch("pipeline_plugins.components.query.sites.open.file_upload.get_iam_client")
    @patch(
        "pipeline_plugins.components.query.sites.open.file_upload.allow_or_raise_auth_failed",
        side_effect=AuthFailedException("bk_sops", None, None, None),
    )
    def test_enforces_project_view_permission(self, mock_allow, _mock_iam, _mock_res):
        request = self._make_request({"bk_biz_id": "1001", "name": "demo.txt"})

        with self.assertRaises(AuthFailedException):
            get_repo_temporary_upload_url(request)

        mock_allow.assert_called_once()

    @patch("pipeline_plugins.components.query.sites.open.file_upload._check_and_get_file_manager")
    @patch("pipeline_plugins.components.query.sites.open.file_upload.res_factory.resources_for_project")
    @patch("pipeline_plugins.components.query.sites.open.file_upload.get_iam_client")
    @patch("pipeline_plugins.components.query.sites.open.file_upload.allow_or_raise_auth_failed")
    def test_succeeds_with_default_and_valid_custom_shims(self, mock_allow, _mock_iam, mock_res, mock_get_manager):
        file_manager = MagicMock()
        file_manager.generate_temporary_url.return_value = {
            "result": True,
            "data": {"url": "https://repo.example.com/upload", "file_path": "frontend_upload/uid/demo.txt"},
        }
        mock_get_manager.return_value = (True, file_manager)

        request = self._make_request({"bk_biz_id": "1001", "name": "demo.txt"})
        response = get_repo_temporary_upload_url(request)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(json.loads(response.content)["result"])
        mock_res.assert_called_once_with(self.project.id, "tenant_a")
        mock_allow.assert_called_once()
        file_manager.generate_temporary_url.assert_called_once_with(
            bk_biz_id=1001, name="demo.txt", shims="frontend_upload"
        )

        file_manager.generate_temporary_url.reset_mock()
        custom_request = self._make_request({"bk_biz_id": "1001", "name": "demo.txt", "shims": "custom_upload-1"})
        custom_response = get_repo_temporary_upload_url(custom_request)
        self.assertEqual(custom_response.status_code, 200)
        file_manager.generate_temporary_url.assert_called_once_with(
            bk_biz_id=1001, name="demo.txt", shims="custom_upload-1"
        )

    @patch("pipeline_plugins.components.query.sites.open.file_upload._check_and_get_file_manager")
    @patch("pipeline_plugins.components.query.sites.open.file_upload.res_factory.resources_for_project")
    @patch("pipeline_plugins.components.query.sites.open.file_upload.get_iam_client")
    @patch("pipeline_plugins.components.query.sites.open.file_upload.allow_or_raise_auth_failed")
    def test_returns_400_when_file_manager_rejects_name(self, _mock_allow, _mock_iam, _mock_res, mock_get_manager):
        file_manager = MagicMock()
        file_manager.generate_temporary_url.side_effect = ValueError("invalid file name")
        mock_get_manager.return_value = (True, file_manager)

        request = self._make_request({"bk_biz_id": "1001", "name": ".."})
        response = get_repo_temporary_upload_url(request)

        self.assertEqual(response.status_code, 400)
        self.assertFalse(json.loads(response.content)["result"])
