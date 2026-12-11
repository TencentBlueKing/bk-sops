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
from pipeline_plugins.components.query.sites.open.file_upload import get_repo_temporary_upload_url

VIEW_MODULE = "pipeline_plugins.components.query.sites.open.file_upload"


class GetRepoTemporaryUploadUrlTenantScopeTestCase(TestCase):
    """SOPS-06：申请上传链接前必须校验业务归属，非法业务 ID 与穿越文件名都不能触达存储层。"""

    def setUp(self):
        self.factory = RequestFactory()
        self.project = Project.objects.create(
            name="biz2", creator="admin", bk_biz_id=2, from_cmdb=True, tenant_id="tenant-a"
        )

    def _request(self, params, tenant_id="tenant-a"):
        request = self.factory.get("/file_upload/get_repo_temporary_upload_url/", params)
        request.user = SimpleNamespace(username="tester", tenant_id=tenant_id)
        return request

    @staticmethod
    def _body(response):
        return json.loads(response.content)

    def test_rejects_missing_biz_id(self):
        response = get_repo_temporary_upload_url(self._request({"name": "a.txt"}))

        body = self._body(response)
        self.assertFalse(body["result"])
        self.assertIn("业务ID不合法", body["message"])

    def test_rejects_non_numeric_biz_id(self):
        response = get_repo_temporary_upload_url(self._request({"bk_biz_id": "not-a-number", "name": "a.txt"}))

        body = self._body(response)
        self.assertFalse(body["result"])
        self.assertIn("业务ID不合法", body["message"])

    def test_rejects_cross_tenant_biz_id(self):
        response = get_repo_temporary_upload_url(self._request({"bk_biz_id": "2", "name": "a.txt"}, tenant_id="tenant-b"))

        body = self._body(response)
        self.assertFalse(body["result"])
        self.assertIn("业务不存在或无权访问", body["message"])

    def test_rejects_missing_name(self):
        response = get_repo_temporary_upload_url(self._request({"bk_biz_id": "2"}))

        body = self._body(response)
        self.assertFalse(body["result"])
        self.assertIn("业务ID和业务名称都应该提供", body["message"])

    def test_rejects_traversal_name(self):
        file_manager = MagicMock()
        file_manager.generate_temporary_url.side_effect = ValueError("非法的文件名: ../../etc/passwd")

        with patch(f"{VIEW_MODULE}._check_and_get_file_manager", return_value=(True, file_manager)):
            response = get_repo_temporary_upload_url(self._request({"bk_biz_id": "2", "name": "../../etc/passwd"}))

        body = self._body(response)
        self.assertFalse(body["result"])
        self.assertIn("非法的文件名", body["message"])

    def test_returns_upload_url_for_same_tenant(self):
        upload_result = {"result": True, "data": {"url": "https://repo.example.com/upload", "file_path": "p/u/a.txt"}}
        file_manager = MagicMock()
        file_manager.generate_temporary_url.return_value = upload_result

        with patch(f"{VIEW_MODULE}._check_and_get_file_manager", return_value=(True, file_manager)):
            response = get_repo_temporary_upload_url(self._request({"bk_biz_id": "2", "name": "a.txt"}))

        self.assertEqual(self._body(response), upload_result)
        file_manager.generate_temporary_url.assert_called_once_with(bk_biz_id=2, name="a.txt", shims="frontend_upload")
