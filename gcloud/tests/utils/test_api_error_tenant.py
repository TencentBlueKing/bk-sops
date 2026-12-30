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

from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from api.utils.request import batch_request
from gcloud.exceptions import ApiRequestError
from gcloud.iam_auth.constants import HTTP_AUTH_FORBIDDEN_CODE
from gcloud.utils.handlers import handle_api_error
from pipeline_plugins.components.collections.sites.open.cc.base import cc_format_prop_data
from pipeline_plugins.components.collections.sites.open.job.base import get_job_tagged_ip_dict


class ApiErrorTenantTest(SimpleTestCase):
    def setUp(self):
        self.permission = {"system_id": "bk_cmdb", "actions": [{"id": "find_business_resource"}]}
        self.denied = {"result": False, "code": HTTP_AUTH_FORBIDDEN_CODE, "permission": self.permission}
        self.headers = {"X-Bk-Tenant-Id": "tencent"}
        self.api = Mock(path="/search")
        self.current = self.enterContext(patch("gcloud.utils.handlers.get_current_tenant_id", return_value="default"))
        self.client = self.enterContext(patch("gcloud.utils.handlers.get_iam_client"))
        self.client.return_value.get_apply_url.return_value = (True, "", "https://iam.example/apply")

    def assert_task_tenant(self):
        self.current.assert_not_called()
        self.client.assert_called_once_with("tencent")
        self.client.return_value.get_apply_url.assert_called_once_with(self.permission)

    def test_first_request(self):
        self.api.return_value = self.denied
        with self.assertRaisesRegex(ApiRequestError, "iam.example/apply"):
            batch_request(self.api, {}, headers=self.headers)
        self.assertEqual(self.api.call_args.kwargs["headers"], self.headers)
        self.assert_task_tenant()

    def test_denied_page_with_empty_data_is_not_silently_skipped(self):
        self.api.side_effect = [{"result": True, "data": {"count": 1}}, dict(self.denied, data={"info": []})]
        with self.assertRaisesRegex(ApiRequestError, "iam.example/apply"):
            batch_request(self.api, {}, headers=self.headers)
        self.assert_task_tenant()

    def test_page_data_error(self):
        self.api.side_effect = [{"result": True, "data": {"count": 1}}, {"result": True, "data": {}}]
        with self.assertRaises(ApiRequestError):
            batch_request(self.api, {}, headers=self.headers)
        self.client.assert_called_once_with("tencent")

    def test_job_status_uses_task_tenant(self):
        job = Mock()
        job.api.get_job_instance_status.return_value = self.denied
        success, message = get_job_tagged_ip_dict("tencent", job, Mock(), 1, 2)
        self.assertFalse(success)
        self.assertIn("iam.example/apply", message)
        self.assert_task_tenant()

    @patch("pipeline_plugins.components.collections.sites.open.cc.base.get_client_by_username")
    def test_cmdb_partial_uses_task_tenant(self, get_client):
        get_client.return_value.api.search_object_attribute.return_value = self.denied
        result = cc_format_prop_data("tencent", "user", "biz", "property", None)
        self.assertFalse(result["result"])
        self.assertIn("iam.example/apply", result["message"])
        self.assert_task_tenant()

    def test_missing_or_empty_header_uses_current_tenant(self):
        self.api.return_value = self.denied
        for headers in (None, {}, {"X-Bk-Tenant-Id": ""}):
            with self.subTest(headers=headers), self.assertRaises(ApiRequestError):
                batch_request(self.api, {}, headers=headers)
        self.assertEqual(self.current.call_count, 3)
        self.assertEqual(self.client.call_count, 3)
        self.client.assert_called_with("default")

    def test_legacy_call_uses_current_tenant(self):
        self.current.return_value = "other"
        handle_api_error("CMDB", "search", {}, self.denied)
        self.client.assert_called_once_with("other")
