# -*- coding: utf-8 -*-
"""SOPS-08 回归：component SDK 的 DEBUG 日志不得出现明文 bk_app_secret / bk_token。"""
from unittest import TestCase, mock

from packages.blueking.component.client import BaseComponentClient

APP_SECRET = "SENTINEL-APP-SECRET"
USER_TOKEN = "SENTINEL-USER-TOKEN"


class ComponentClientLogMaskingTestCase(TestCase):
    def _request(self, method, params=None, data=None):
        client = BaseComponentClient(app_code="bk-sops", app_secret=APP_SECRET, language="zh-hans")
        with mock.patch("packages.blueking.component.client.requests.request") as mock_request:
            with self.assertLogs("component", level="DEBUG") as captured:
                client.request(method, "https://example.com/api/c/comp/modify/", params=params, data=data)
        return mock_request, "\n".join(captured.output)

    def test_get_masks_auth_header(self):
        _, output = self._request("GET", params={"bk_username": "zhangsan", "bk_token": USER_TOKEN})

        self.assertNotIn(APP_SECRET, output)
        self.assertNotIn(USER_TOKEN, output)
        self.assertIn("******", output)
        # 排障仍需保留调用方式与业务参数
        self.assertIn("zhangsan", output)
        self.assertIn("example.com", output)
        self.assertEqual(len(output.splitlines()), 1)

    def test_post_masks_secret_in_body_and_header(self):
        _, output = self._request("POST", data={"bk_token": USER_TOKEN, "bk_biz_id": 2})

        self.assertNotIn(APP_SECRET, output)
        self.assertNotIn(USER_TOKEN, output)
        self.assertIn("bk_biz_id", output)
