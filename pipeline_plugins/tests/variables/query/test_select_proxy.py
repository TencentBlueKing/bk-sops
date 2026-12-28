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

from django.test import RequestFactory, SimpleTestCase, override_settings
from requests import Response

from pipeline_plugins.variables.query.sites.open.select import variable_select_source_data_proxy


def _make_response(status_code, content=b"", headers=None):
    response = Response()
    response.status_code = status_code
    response._content = content
    if headers:
        response.headers.update(headers)
    return response


@override_settings(
    ENABLE_HTTP_PLUGIN_DOMAINS_CHECK=True,
    ALLOWED_HTTP_PLUGIN_DOMAINS="example.com",
    HTTP_PLUGIN_VERIFY_SSL=True,
    HTTP_PLUGIN_MAX_REDIRECTS=2,
)
class VariableSelectSourceDataProxyTestCase(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    @patch("gcloud.utils.validate.requests.Session.request")
    def test_rejects_disallowed_domain(self, session_request):
        request = self.factory.get("/variable_select_source_data_proxy/", {"url": "https://other.invalid/options"})

        response = variable_select_source_data_proxy(request)

        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        self.assertFalse(body["result"])
        self.assertIn("example.com", body["message"])
        session_request.assert_not_called()

    @patch("gcloud.utils.validate.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("93.184.216.34", 0))])
    @patch("gcloud.utils.validate.requests.Session.request")
    def test_rejects_redirect_to_private_ip(self, session_request, _resolve):
        session_request.return_value = _make_response(302, headers={"Location": "http://127.0.0.1/options"})
        request = self.factory.get("/variable_select_source_data_proxy/", {"url": "https://api.example.com/options"})

        response = variable_select_source_data_proxy(request)

        body = json.loads(response.content)
        self.assertFalse(body["result"])
        self.assertIn("example.com", body["message"])
        session_request.assert_called_once()
        self.assertIs(session_request.call_args.kwargs["verify"], True)
        self.assertIs(session_request.call_args.kwargs["allow_redirects"], False)

    @override_settings(HTTP_PLUGIN_VERIFY_SSL=False)
    @patch("gcloud.utils.validate.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("93.184.216.34", 0))])
    @patch("gcloud.utils.validate.requests.Session.request")
    def test_returns_json_and_respects_verify_ssl_setting(self, session_request, _resolve):
        session_request.return_value = _make_response(200, content=b'[{"text": "A", "value": "a"}]')
        request = self.factory.get("/variable_select_source_data_proxy/", {"url": "https://api.example.com/options"})

        response = variable_select_source_data_proxy(request)

        self.assertEqual(json.loads(response.content), [{"text": "A", "value": "a"}])
        self.assertIs(session_request.call_args.kwargs["verify"], False)
