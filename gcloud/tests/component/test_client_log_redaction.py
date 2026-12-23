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

from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from packages.blueking.component.client import BaseComponentClient, ComponentClientWithSignature
from packages.blueking.component.utils import dump_masked, mask_headers, mask_sensitive_data, mask_url_query


class ComponentClientLogRedactionTestCase(SimpleTestCase):
    def test_utils_mask_sensitive_fields_headers_and_query(self):
        masked = mask_sensitive_data(
            {
                "bk_app_code": "bk_sops",
                "bk_app_secret": "app-secret-val",
                "bk_token": "token-val",
                "password": "pwd-val",
                "items": [{"access_token": "item-token", "id": 1}],
            }
        )
        self.assertEqual(masked["bk_app_code"], "bk_sops")
        self.assertEqual(masked["bk_app_secret"], "******")
        self.assertEqual(masked["bk_token"], "******")
        self.assertEqual(masked["password"], "******")
        self.assertEqual(masked["items"][0]["access_token"], "******")
        self.assertEqual(masked["items"][0]["id"], 1)

        headers = mask_headers(
            {
                "X-Bkapi-Authorization": '{"bk_app_secret": "hdr-secret"}',
                "Authorization": "Bearer hdr-token",
                "X-Bk-Tenant-Id": "default",
            }
        )
        self.assertEqual(headers["X-Bkapi-Authorization"], "******")
        self.assertEqual(headers["Authorization"], "******")
        self.assertEqual(headers["X-Bk-Tenant-Id"], "default")

        url = mask_url_query("https://esb.example.com/api?bk_token=qtok&ticket=qtkt&bk_biz_id=2")
        self.assertIn("bk_biz_id=2", url)
        self.assertNotIn("qtok", url)
        self.assertNotIn("qtkt", url)
        self.assertNotIn("secret-text", dump_masked({"client_secret": "secret-text"}))

    @patch("packages.blueking.component.client.requests.request", return_value=MagicMock(status_code=200))
    def test_base_component_client_masks_debug_logs_and_sends_real_credentials(self, mock_request):
        client = BaseComponentClient(
            app_code="bk_sops",
            app_secret="real-app-secret-value",
            common_args={"bk_username": "alice"},
        )

        with self.assertLogs("component", level="DEBUG") as captured:
            client.request(
                "POST",
                "https://esb.example.com/api/v2/test/?bk_token=url-secret-token&bk_biz_id=1",
                params={"ticket": "param-ticket-secret", "page": 1},
                data={"bk_token": "body-user-token", "password": "body-password", "name": "demo"},
                headers={"Authorization": "Bearer custom-bearer", "X-Bk-Tenant-Id": "tenant_a"},
            )

        logs = "\n".join(captured.output)
        self.assertIn("bk_biz_id=1", logs)
        self.assertIn("demo", logs)
        self.assertIn("tenant_a", logs)
        self.assertNotIn("real-app-secret-value", logs)
        self.assertNotIn("url-secret-token", logs)
        self.assertNotIn("param-ticket-secret", logs)
        self.assertNotIn("body-user-token", logs)
        self.assertNotIn("body-password", logs)
        self.assertNotIn("custom-bearer", logs)

        sent_headers = mock_request.call_args.kwargs["headers"]
        self.assertIn("real-app-secret-value", sent_headers["X-Bkapi-Authorization"])

    @patch("packages.blueking.component.client.get_signature", return_value="raw-signature-value")
    @patch("packages.blueking.component.client.requests.request", return_value=MagicMock(status_code=200))
    def test_signature_component_client_masks_signature_and_tokens_in_debug_logs(self, mock_request, _mock_sig):
        client = ComponentClientWithSignature(app_code="bk_sops", app_secret="real-app-secret-value")

        with self.assertLogs("component", level="DEBUG") as captured:
            client.request(
                "GET",
                "https://esb.example.com/api/v2/test/?secret=url-secret",
                params={"bk_token": "sig-user-token", "bk_biz_id": 2},
                headers={"Authorization": "Bearer sig-bearer"},
            )

        logs = "\n".join(captured.output)
        self.assertIn("bk_biz_id", logs)
        self.assertNotIn("raw-signature-value", logs)
        self.assertNotIn("sig-user-token", logs)
        self.assertNotIn("url-secret", logs)
        self.assertNotIn("sig-bearer", logs)
        self.assertEqual(mock_request.call_args.kwargs["params"]["bk_signature"], "raw-signature-value")
