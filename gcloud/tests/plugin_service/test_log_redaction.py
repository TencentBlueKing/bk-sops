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
from unittest.mock import patch

import requests
from django.test import SimpleTestCase
from requests import Response

from plugin_service.client_decorators import data_parser, json_response_decoder
from plugin_service.conf import PLUGIN_CLIENT_LOGGER
from plugin_service.plugin_client import PluginServiceApiClient
from plugin_service.utils import dump_masked, mask_headers, mask_sensitive_data, mask_url_query


def _make_response(status_code, content=b"{}"):
    response = Response()
    response.status_code = status_code
    response._content = content
    return response


class PluginServiceLogRedactionTestCase(SimpleTestCase):
    def test_mask_helpers_redact_nested_fields_headers_and_query(self):
        payload = {
            "bk_app_code": "bk_sops",
            "bk_app_secret": "raw-app-secret",
            "nested": {
                "bk_token": "raw-user-token",
                "db_password": "raw-password",
                "normal_field": "visible-value",
            },
            "json_str": json.dumps({"access_token": "raw-json-token", "name": "ok"}),
        }
        masked = mask_sensitive_data(payload)

        self.assertEqual(masked["bk_app_code"], "bk_sops")
        self.assertEqual(masked["bk_app_secret"], "******")
        self.assertEqual(masked["nested"]["bk_token"], "******")
        self.assertEqual(masked["nested"]["db_password"], "******")
        self.assertEqual(masked["nested"]["normal_field"], "visible-value")
        self.assertNotIn("raw-json-token", masked["json_str"])
        self.assertIn("ok", masked["json_str"])

        headers = {
            "Content-Type": "application/json",
            "X-Bk-Tenant-Id": "default",
            "X-Bkapi-Authorization": '{"bk_app_secret": "hdr-secret"}',
            "Authorization": "Bearer hdr-token",
            "X-Custom": "ignored-by-allowlist",
        }
        filtered = mask_headers(headers, allowlist=("content-type", "x-bk-tenant-id"))
        self.assertEqual(filtered, {"Content-Type": "application/json", "X-Bk-Tenant-Id": "default"})

        all_masked = mask_headers(headers)
        self.assertEqual(all_masked["X-Bkapi-Authorization"], "******")
        self.assertEqual(all_masked["Authorization"], "******")

        masked_url = mask_url_query("https://api.example.com/v1?bk_token=tok123&ticket=tkt9&page=1&secret=s1")
        self.assertIn("page=1", masked_url)
        self.assertNotIn("tok123", masked_url)
        self.assertNotIn("tkt9", masked_url)
        self.assertNotIn("s1", masked_url)

    @patch("plugin_service.plugin_client.env.BKAPP_INVOKE_PAAS_RETRY_NUM", 2)
    @patch("plugin_service.plugin_client.requests.post")
    def test_request_api_logs_single_line_after_response_with_masked_fields(self, mock_post):
        mock_post.return_value = _make_response(200, b'{"result": true}')
        headers = {
            "Content-Type": "application/json",
            "X-Bk-Tenant-Id": "tenant_a",
            "X-Bkapi-Authorization": json.dumps({"bk_app_code": "app", "bk_app_secret": "very-secret-hdr"}),
            "Authorization": "Bearer raw-bearer-token",
        }
        body = json.dumps({"bk_token": "raw-body-token", "plugin_code": "demo_plugin"})

        with self.assertLogs(PLUGIN_CLIENT_LOGGER, level="INFO") as captured:
            resp = PluginServiceApiClient._request_api_and_error_retry(
                "https://paas.example.com/api?bk_token=raw-query-token&limit=10",
                method="post",
                headers=headers,
                params={"ticket": "raw-param-ticket", "offset": 0},
                data=body,
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(captured.output), 1)
        log_line = captured.output[0]
        self.assertIn("status=200", log_line)
        self.assertIn("duration_ms=", log_line)
        self.assertIn("invoke_num=1", log_line)
        self.assertIn("Content-Type", log_line)
        self.assertIn("X-Bk-Tenant-Id", log_line)
        self.assertIn("demo_plugin", log_line)
        self.assertNotIn("very-secret-hdr", log_line)
        self.assertNotIn("raw-bearer-token", log_line)
        self.assertNotIn("raw-body-token", log_line)
        self.assertNotIn("raw-query-token", log_line)
        self.assertNotIn("raw-param-ticket", log_line)
        self.assertNotIn("X-Bkapi-Authorization", log_line)

    @patch("plugin_service.plugin_client.env.BKAPP_INVOKE_PAAS_RETRY_NUM", 2)
    @patch(
        "plugin_service.plugin_client.requests.get",
        side_effect=requests.ConnectionError("connection reset"),
    )
    def test_request_api_reraises_last_error_when_retries_exhausted(self, mock_get):
        with self.assertLogs(PLUGIN_CLIENT_LOGGER, level="ERROR"):
            with self.assertRaises(requests.ConnectionError):
                PluginServiceApiClient._request_api_and_error_retry(
                    "https://paas.example.com/api",
                    method="get",
                    headers={"Authorization": "Bearer secret-token"},
                )

        self.assertEqual(mock_get.call_count, 2)

    def test_decorators_mask_params_and_truncate_error_response_without_mutating_kwargs(self):
        long_body = ('{"detail": "' + ("x" * 1000) + '", "bk_token": "resp-secret-token"}').encode("utf-8")

        @json_response_decoder
        def fake_call(payload, inject_authorization=None):
            return _make_response(500, long_body)

        auth_arg = {"bk_token": "caller-secret-token"}
        with self.assertLogs(PLUGIN_CLIENT_LOGGER, level="ERROR") as captured:
            result = fake_call({"password": "arg-password", "name": "demo"}, inject_authorization=auth_arg)

        self.assertFalse(result["result"])
        self.assertEqual(auth_arg["bk_token"], "caller-secret-token")
        combined = result["message"] + "\n" + "\n".join(captured.output)
        self.assertNotIn("caller-secret-token", combined)
        self.assertNotIn("arg-password", combined)
        self.assertNotIn("resp-secret-token", combined)
        self.assertIn("...(truncated)", "\n".join(captured.output))

        @data_parser
        def failing_call(payload, api_key=None):
            raise RuntimeError("upstream failed")

        ok, err_data = failing_call({"secret_key": "nested-secret"}, api_key="kw-secret")
        self.assertFalse(ok)
        self.assertNotIn("nested-secret", err_data["message"])
        self.assertNotIn("kw-secret", err_data["message"])

    def test_dump_masked_truncates_long_output(self):
        text = dump_masked({"a": "v" * 200}, max_length=50)
        self.assertTrue(text.endswith("...(truncated)"))
