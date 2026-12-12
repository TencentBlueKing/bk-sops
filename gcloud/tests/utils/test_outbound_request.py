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

import ipaddress
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

import requests
from django.test import SimpleTestCase, override_settings
from requests import Response

from gcloud.taskflow3.celery.tasks import ai_wechat_group_notify_request
from gcloud.utils.validate import (
    DomainValidator,
    OutboundCallbackValidator,
    OutboundRequestValidationError,
    PinnedAddressHTTPAdapter,
    _record_resolved_ips,
    safe_outbound_request,
)


def _addrinfo(ip):
    return [(0, 0, 0, "", (ip, 0))]


def _make_response(status_code, headers=None, content=b""):
    response = Response()
    response.status_code = status_code
    if headers:
        response.headers.update(headers)
    response._content = content
    return response


class PinnedAddressHTTPAdapterTestCase(SimpleTestCase):
    def test_https_pool_attributes_preserve_sni_and_assert_hostname(self):
        for verify in (True, False):
            with self.subTest(verify=verify):
                adapter = PinnedAddressHTTPAdapter(resolved_ip="93.184.216.34", original_hostname="api.example.com")
                prepared = requests.Request("GET", "https://api.example.com:8443/v1/items").prepare()
                host_params, pool_kwargs = adapter.build_connection_pool_key_attributes(prepared, verify=verify)
                adapter.add_headers(prepared)

                self.assertEqual(host_params["host"], "93.184.216.34")
                self.assertEqual(host_params["port"], 8443)
                self.assertEqual(pool_kwargs["server_hostname"], "api.example.com")
                self.assertEqual(pool_kwargs["assert_hostname"], "api.example.com")
                self.assertEqual(prepared.headers["Host"], "api.example.com:8443")

    def test_host_header_omits_default_port_and_userinfo(self):
        adapter = PinnedAddressHTTPAdapter(resolved_ip="93.184.216.34", original_hostname="api.example.com")
        prepared = requests.Request("GET", "https://user:pass@api.example.com:443/resource").prepare()
        adapter.add_headers(prepared)

        self.assertEqual(prepared.headers["Host"], "api.example.com")

    def test_connects_directly_to_pinned_ip_with_original_host_header(self):
        received = {}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                received["host"] = self.headers.get("Host")
                received["path"] = self.path
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *args):
                return

        server = HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()

        def local_validator(url):
            _record_resolved_ips("pinned.example.test", [ipaddress.ip_address("127.0.0.1")])
            return True, []

        import socket

        real_getaddrinfo = socket.getaddrinfo
        seen_hosts = []

        def checked_getaddrinfo(host, *args, **kwargs):
            seen_hosts.append(host)
            self.assertEqual(host, "127.0.0.1")
            return real_getaddrinfo(host, *args, **kwargs)

        try:
            with patch("socket.getaddrinfo", side_effect=checked_getaddrinfo):
                response = safe_outbound_request(
                    "GET",
                    f"http://pinned.example.test:{port}/ping?x=1",
                    validator=local_validator,
                    max_redirects=0,
                    timeout=5,
                )
        finally:
            thread.join(2)
            server.server_close()

        self.assertEqual(seen_hosts, ["127.0.0.1"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True})
        self.assertEqual(received["host"], f"pinned.example.test:{port}")
        self.assertEqual(received["path"], "/ping?x=1")


@override_settings(
    ENABLE_HTTP_PLUGIN_DOMAINS_CHECK=True,
    ALLOWED_HTTP_PLUGIN_DOMAINS="example.com,cdn.example.org",
)
class SafeOutboundRequestRedirectTestCase(SimpleTestCase):
    def test_follows_validated_multi_hop_redirects_and_strips_cross_origin_headers(self):
        dns_map = {
            "api.example.com": _addrinfo("93.184.216.10"),
            "cdn.example.org": _addrinfo("93.184.216.20"),
        }
        calls = []

        def fake_getaddrinfo(hostname, *args, **kwargs):
            return dns_map[hostname]

        responses = [
            _make_response(302, headers={"Location": "/step-two"}),
            _make_response(303, headers={"Location": "https://cdn.example.org/final"}),
            _make_response(200, content=b'{"done": true}'),
        ]

        def fake_request(session_self, method, url, **kwargs):
            calls.append(
                {
                    "method": method,
                    "url": url,
                    "headers": dict(kwargs.get("headers") or {}),
                    "data": kwargs.get("data"),
                    "allow_redirects": kwargs.get("allow_redirects"),
                    "adapter": session_self.adapters.get("https://"),
                }
            )
            return responses.pop(0)

        with patch("gcloud.utils.validate.socket.getaddrinfo", side_effect=fake_getaddrinfo) as lookup:
            with patch("gcloud.utils.validate.requests.Session.request", autospec=True, side_effect=fake_request):
                response = safe_outbound_request(
                    "POST",
                    "https://api.example.com/start",
                    validator=DomainValidator.validate,
                    max_redirects=3,
                    verify=True,
                    headers={"Authorization": "Bearer secret", "Content-Type": "application/json", "X-Trace": "1"},
                    data=b'{"a": 1}',
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(lookup.call_count, 3)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0]["method"], "POST")
        self.assertEqual(calls[0]["adapter"].resolved_ip, "93.184.216.10")
        self.assertEqual(calls[1]["method"], "GET")
        self.assertEqual(calls[1]["url"], "https://api.example.com/step-two")
        self.assertIsNone(calls[1]["data"])
        self.assertIn("Authorization", calls[1]["headers"])
        self.assertNotIn("Content-Type", calls[1]["headers"])
        self.assertEqual(calls[2]["url"], "https://cdn.example.org/final")
        self.assertEqual(calls[2]["adapter"].resolved_ip, "93.184.216.20")
        self.assertNotIn("Authorization", calls[2]["headers"])
        self.assertEqual(calls[2]["headers"]["X-Trace"], "1")
        self.assertTrue(all(call["allow_redirects"] is False for call in calls))

    def test_rejects_redirect_hop_to_disallowed_target_before_connecting(self):
        with patch("gcloud.utils.validate.socket.getaddrinfo", return_value=_addrinfo("93.184.216.10")):
            with patch(
                "gcloud.utils.validate.requests.Session.request",
                return_value=_make_response(302, headers={"Location": "http://127.0.0.1/private"}),
            ) as session_request:
                with self.assertRaises(OutboundRequestValidationError) as ctx:
                    safe_outbound_request(
                        "GET",
                        "https://api.example.com/redirect",
                        validator=DomainValidator.validate,
                        max_redirects=3,
                    )

        self.assertEqual(ctx.exception.allowed_domains, ["example.com", "cdn.example.org"])
        session_request.assert_called_once()

    def test_raises_too_many_redirects_when_max_hops_exceeded(self):
        with patch("gcloud.utils.validate.socket.getaddrinfo", return_value=_addrinfo("93.184.216.10")):
            with patch(
                "gcloud.utils.validate.requests.Session.request",
                return_value=_make_response(302, headers={"Location": "/next"}),
            ) as session_request:
                with self.assertRaises(requests.TooManyRedirects):
                    safe_outbound_request(
                        "GET",
                        "https://api.example.com/loop",
                        validator=DomainValidator.validate,
                        max_redirects=2,
                    )

        self.assertEqual(session_request.call_count, 3)

    def test_max_redirects_zero_returns_redirect_response_directly(self):
        with patch("gcloud.utils.validate.socket.getaddrinfo", return_value=_addrinfo("93.184.216.10")):
            with patch(
                "gcloud.utils.validate.requests.Session.request",
                return_value=_make_response(302, headers={"Location": "/next"}),
            ) as session_request:
                response = safe_outbound_request(
                    "GET",
                    "https://api.example.com/once",
                    validator=DomainValidator.validate,
                    max_redirects=0,
                )

        self.assertEqual(response.status_code, 302)
        session_request.assert_called_once()


@override_settings(
    ENABLE_OUTBOUND_CALLBACK_DOMAINS_CHECK=True,
    ALLOWED_OUTBOUND_CALLBACK_DOMAINS="callback.example.com",
    ALLOWED_AI_NOTIFY_WEBHOOK_DOMAINS="qyapi.weixin.qq.com",
)
class AiWechatGroupNotifyRequestTestCase(SimpleTestCase):
    @patch("gcloud.utils.validate.socket.getaddrinfo", return_value=_addrinfo("93.184.216.34"))
    def test_ai_notify_pins_resolved_ip_and_disables_redirects(self, lookup):
        mounted_adapters = []

        def fake_request(session_self, *args, **kwargs):
            mounted_adapters.append(session_self.adapters.get("https://"))
            self.assertIs(kwargs.get("allow_redirects"), False)
            return _make_response(200)

        with patch("gcloud.utils.validate.requests.Session.request", autospec=True, side_effect=fake_request):
            ai_wechat_group_notify_request(
                url="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo",
                chat_id="chat-1",
                content="summary",
                sent_wehchat_msg_type="markdown",
                msg_type="task_finished",
                task_id="100",
            )

        lookup.assert_called_once()
        self.assertEqual(len(mounted_adapters), 1)
        self.assertIsInstance(mounted_adapters[0], PinnedAddressHTTPAdapter)
        self.assertEqual(mounted_adapters[0].resolved_ip, "93.184.216.34")

    @patch("gcloud.utils.validate.requests.Session.request")
    def test_ai_notify_skips_disallowed_host(self, session_request):
        ai_wechat_group_notify_request(
            url="https://other.invalid/webhook",
            chat_id="chat-1",
            content="summary",
            sent_wehchat_msg_type="markdown",
            msg_type="task_finished",
            task_id="100",
        )

        session_request.assert_not_called()

    @patch("gcloud.utils.validate.socket.getaddrinfo", return_value=_addrinfo("93.184.216.34"))
    def test_outbound_callback_validator_remains_compatible(self, _lookup):
        valid, allowed_domains = OutboundCallbackValidator.validate("https://callback.example.com/hook")
        self.assertTrue(valid)
        self.assertEqual(allowed_domains, [])
