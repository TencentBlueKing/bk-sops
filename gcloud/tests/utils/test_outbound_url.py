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

from gcloud.utils.validate import outbound_request_options, validate_outbound_url

VALIDATE_MODULE = "gcloud.utils.validate"


class ValidateOutboundUrlTestCase(TestCase):
    """SOPS-15：出站地址必须限定 http(s) 且不能落在内网/保留地址。"""

    def test_rejects_non_http_scheme(self):
        for url in ("file:///etc/passwd", "gopher://example.com/hook", "ftp://example.com/hook"):
            valid, _ = validate_outbound_url(url)
            self.assertFalse(valid, url)

    def test_rejects_internal_address_literals(self):
        for url in (
            "http://127.0.0.1/hook",
            "http://10.0.0.1/hook",
            "http://192.168.1.1/hook",
            "http://169.254.169.254/latest/meta-data",
            "http://[::1]/hook",
        ):
            valid, _ = validate_outbound_url(url)
            self.assertFalse(valid, url)

    def test_rejects_localhost_domain(self):
        valid, _ = validate_outbound_url("http://localhost/hook")
        self.assertFalse(valid)

    def test_accepts_public_address(self):
        valid, reason = validate_outbound_url("https://8.8.8.8/hook")
        self.assertTrue(valid, reason)

    def test_rejects_empty_url(self):
        self.assertFalse(validate_outbound_url(None)[0])
        self.assertFalse(validate_outbound_url("")[0])


class OutboundRequestOptionsTestCase(TestCase):
    """出站请求统一关闭重定向，并按配置决定是否校验 TLS。"""

    @override_settings(HTTP_PLUGIN_VERIFY_SSL=True)
    def test_options_disable_redirect_and_verify_tls(self):
        options = outbound_request_options()

        self.assertFalse(options["allow_redirects"])
        self.assertTrue(options["verify"])

    @override_settings(HTTP_PLUGIN_VERIFY_SSL=False)
    def test_verify_can_be_disabled_for_self_signed_endpoints(self):
        self.assertFalse(outbound_request_options()["verify"])

    def test_verify_defaults_to_true_when_setting_missing(self):
        with mock.patch(f"{VALIDATE_MODULE}.settings", SimpleNamespace()):
            self.assertTrue(outbound_request_options()["verify"])
