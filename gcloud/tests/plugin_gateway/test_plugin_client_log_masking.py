# -*- coding: utf-8 -*-
"""SOPS-08 回归：插件代理日志不得出现明文凭据，同时保留可检索的请求内容。"""

import json
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from plugin_service.plugin_client import PluginServiceApiClient, _dump_request_body, _summarize_files
from plugin_service.utils import mask_headers, mask_sensitive_data

USER_TOKEN = "SENTINEL-USER-TOKEN"
APP_SECRET = "SENTINEL-APP-SECRET"
PLUGIN_URL = "https://bkapi.example.com/api/bk_plugin_demo/prod/plugin_api_dispatch"


class PluginClientLogMaskingTestCase(SimpleTestCase):
    @staticmethod
    def _headers():
        return {
            "X-Bkapi-Authorization": json.dumps(
                {"bk_app_code": "bk-sops", "bk_app_secret": APP_SECRET, "bk_token": USER_TOKEN}
            ),
            "X-Bk-Tenant-Id": "default",
            "Content-Type": "application/json",
            "X-Bk-Plugin-User": "zhangsan",
        }

    def _request(self, response, retry=True):
        with patch("plugin_service.plugin_client.requests") as mock_requests:
            mock_requests.post.return_value = response
            with self.assertLogs("root", level="INFO") as captured:
                result = PluginServiceApiClient._request_api_and_error_retry(
                    PLUGIN_URL,
                    method="post",
                    retry=retry,
                    data=json.dumps(
                        {
                            "method": "POST",
                            "url": "/join_host",
                            "username": "zhangsan",
                            "data": {"password": "******", "target": "10.0.0.1"},
                        }
                    ),
                    headers=self._headers(),
                    sensitive_data={"password": "******", "target": "10.0.0.1"},
                )
        return result, "\n".join(captured.output)

    def test_log_masks_credentials_and_keeps_request_content(self):
        _, output = self._request(Mock(status_code=200))

        self.assertNotIn(USER_TOKEN, output)
        self.assertNotIn(APP_SECRET, output)
        self.assertIn("******", output)
        self.assertIn("status=200", output)
        # 排障所需的用户名、目标 IP、插件地址仍可检索
        self.assertIn("zhangsan", output)
        self.assertIn("10.0.0.1", output)
        self.assertIn("bk_plugin_demo", output)
        # 沿用原有单行前缀，保证已有告警/检索规则继续命中
        self.assertIn("[PluginServiceApiClient] request url", output)
        self.assertIn("with method post and kwargs", output)
        # 根 logger 同时挂了两个纯文本 handler，输出必须保持单行
        self.assertEqual(len(output.splitlines()), 1)

    def test_non_2xx_keeps_status_and_returns_response(self):
        response = Mock(status_code=500)
        response.raise_for_status.side_effect = Exception("500 Server Error")

        result, output = self._request(response, retry=False)

        self.assertIs(result, response)
        self.assertIn("status=500", output)
        self.assertNotIn(USER_TOKEN, output)

    def test_retry_exhausted_raises_last_error(self):
        response = Mock(status_code=500)
        response.raise_for_status.side_effect = Exception("500 Server Error")

        with self.assertRaisesRegex(Exception, "500 Server Error"):
            self._request(response)

    def test_mask_sensitive_data_recurses_by_key_name(self):
        masked = mask_sensitive_data(
            {"auth": {"bk_token": USER_TOKEN, "user": "zhangsan"}, "items": [{"password": "p@ss"}]}
        )

        self.assertEqual(masked["auth"], {"bk_token": "******", "user": "zhangsan"})
        self.assertEqual(masked["items"], [{"password": "******"}])

    def test_mask_headers_only_keeps_whitelist(self):
        masked = mask_headers(self._headers())

        self.assertEqual(masked["Content-Type"], "application/json")
        self.assertEqual(masked["X-Bk-Tenant-Id"], "default")
        self.assertEqual(masked["X-Bkapi-Authorization"], "******")
        self.assertEqual(masked["X-Bk-Plugin-User"], "******")

    def test_non_json_body_is_omitted(self):
        self.assertIn("omitted(non-json", _dump_request_body("raw=1"))
        self.assertIn("omitted(binary", _dump_request_body(b"raw"))

    def test_upload_files_log_only_names(self):
        summary = _summarize_files({"file": ("a.txt", b"SENTINEL-CONTENT")})

        self.assertEqual(summary, {"file": "a.txt"})
        self.assertNotIn("SENTINEL-CONTENT", json.dumps(summary))
