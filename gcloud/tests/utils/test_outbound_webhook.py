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

from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from requests import Response
from webhook.api import verify_webhook_endpoint
from webhook.handlers import Webhooker

from gcloud.utils.validate import PinnedAddressHTTPAdapter


@override_settings(ENABLE_OUTBOUND_CALLBACK_DOMAINS_CHECK=True, ALLOWED_OUTBOUND_CALLBACK_DOMAINS="hook.example.com")
class OutboundWebhookTestCase(SimpleTestCase):
    @patch("gcloud.utils.validate.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("93.184.216.34", 0))])
    @patch("gcloud.utils.validate.requests.Session.request")
    def test_verification_preserves_success_and_rejects_redirects(self, session_request, _resolve):
        for status in (204, 307):
            with self.subTest(status=status):
                response = Response()
                response.status_code = status
                session_request.return_value = response
                result = verify_webhook_endpoint({"url": "https://hook.example.com/event"})
                self.assertEqual(result.ok, status == 204)
                self.assertIs(session_request.call_args.kwargs["allow_redirects"], False)

    @patch("gcloud.utils.validate.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("93.184.216.34", 0))])
    @patch("gcloud.utils.validate.requests.Session.request")
    @patch("webhook.handlers.History.objects.create")
    def test_queued_delivery_validates_destination_and_does_not_follow_redirects(
        self, history, session_request, _resolve
    ):
        task = Webhooker.send_webhook_task
        response = Response()
        response.status_code = 307
        response._content = b""
        session_request.return_value = response
        webhook_data = {"code": "test", "scope_type": "template", "scope_code": "1", "interval": 1, "retry_times": 1}
        with patch.object(task, "retry", side_effect=RuntimeError("expected retry")):
            for url, status in (("https://hook.example.com/event", 307), ("https://other.example.org/event", None)):
                with self.subTest(url=url), self.assertRaisesRegex(RuntimeError, "expected retry"):
                    task.run(
                        request_config={"method": "post", "url": url},
                        event_code="test",
                        delivery_id="delivery",
                        webhook_data=webhook_data,
                    )
                self.assertIs(history.call_args.kwargs["success"], False)
                self.assertEqual(history.call_args.kwargs["status_code"], status)
        session_request.assert_called_once()
        self.assertIs(session_request.call_args.kwargs["allow_redirects"], False)

    @patch("gcloud.utils.validate.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("93.184.216.34", 0))])
    def test_verification_pins_resolved_ip_on_session_adapter(self, _resolve):
        mounted_adapters = []

        def fake_request(session_self, *args, **kwargs):
            mounted_adapters.append(session_self.adapters.get("https://"))
            response = Response()
            response.status_code = 204
            return response

        with patch("gcloud.utils.validate.requests.Session.request", autospec=True, side_effect=fake_request):
            result = verify_webhook_endpoint({"url": "https://hook.example.com/event"})

        self.assertTrue(result.ok)
        self.assertEqual(len(mounted_adapters), 1)
        self.assertIsInstance(mounted_adapters[0], PinnedAddressHTTPAdapter)
        self.assertEqual(mounted_adapters[0].resolved_ip, "93.184.216.34")
        self.assertEqual(mounted_adapters[0].original_hostname, "hook.example.com")
