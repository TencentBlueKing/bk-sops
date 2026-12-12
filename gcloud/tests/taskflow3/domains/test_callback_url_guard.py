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
import socket
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings
from requests import Response

from gcloud.constants import CallbackStatus
from gcloud.taskflow3.celery.tasks import task_callback
from gcloud.taskflow3.domains.callback import TaskCallBacker
from gcloud.utils.validate import PinnedAddressHTTPAdapter


@contextmanager
def acquired_lock(*args, **kwargs):
    yield True, None


class TaskCallBackerUrlGuardTestCase(SimpleTestCase):
    def build_callbacker(self):
        record = MagicMock(
            url="https://callback.example.net/callback", extra_info=json.dumps({"callback_version": "v2"})
        )
        with patch("gcloud.taskflow3.domains.callback.TaskCallBackRecord.objects.filter") as record_filter:
            record_filter.return_value.first.return_value = record
            return TaskCallBacker(1), record

    @patch("gcloud.utils.validate.requests.Session.request")
    @patch("gcloud.taskflow3.domains.callback.settings", MagicMock())
    @patch("gcloud.taskflow3.domains.callback.redis_lock", acquired_lock)
    @patch("gcloud.taskflow3.domains.callback.OutboundCallbackValidator.validate", return_value=(False, []))
    def test_rejected_host_is_marked_failed_without_retry(self, _validate, session_request):
        callbacker, record = self.build_callbacker()

        result = callbacker._url_callback()

        self.assertIsNone(result)
        session_request.assert_not_called()
        self.assertEqual(record.status, CallbackStatus.FAIL.value)
        self.assertEqual(json.loads(record.extra_info)["callback_error"], "callback_url host is not allowed")
        record.save.assert_called_once()

    @override_settings(
        ENABLE_OUTBOUND_CALLBACK_DOMAINS_CHECK=True,
        ALLOWED_OUTBOUND_CALLBACK_DOMAINS="callback.example.net",
        REQUEST_RETRY_NUMBER=1,
    )
    @patch("gcloud.taskflow3.domains.callback.settings", MagicMock())
    @patch("gcloud.taskflow3.domains.callback.redis_lock", acquired_lock)
    @patch("gcloud.utils.validate.socket.getaddrinfo", side_effect=socket.gaierror(socket.EAI_AGAIN, "temporary"))
    @patch("gcloud.utils.validate.requests.Session.request")
    def test_dns_failure_is_retried_without_sending(self, session_request, lookup):
        callbacker, record = self.build_callbacker()
        with patch("gcloud.taskflow3.celery.tasks.TaskCallBacker", return_value=callbacker):
            with patch.object(task_callback, "apply_async") as enqueue:
                task_callback(task_id=1)

        lookup.assert_called_once()
        session_request.assert_not_called()
        record.save.assert_not_called()
        self.assertEqual(enqueue.call_args.kwargs["kwargs"]["retry_times"], 1)

    @patch("gcloud.taskflow3.domains.callback.settings", MagicMock())
    @patch("gcloud.taskflow3.domains.callback.redis_lock", acquired_lock)
    @patch("gcloud.taskflow3.domains.callback.OutboundCallbackValidator.validate", return_value=(True, []))
    @patch("gcloud.utils.validate.requests.Session.request")
    def test_redirect_is_not_success_or_followed(self, session_request, _validate):
        callbacker, _record = self.build_callbacker()
        response = Response()
        response.status_code = 302
        session_request.return_value = response

        self.assertFalse(callbacker.callback())
        self.assertIs(session_request.call_args.kwargs["allow_redirects"], False)

    @override_settings(
        ENABLE_OUTBOUND_CALLBACK_DOMAINS_CHECK=True,
        ALLOWED_OUTBOUND_CALLBACK_DOMAINS="callback.example.net",
    )
    @patch("gcloud.taskflow3.domains.callback.settings", MagicMock())
    @patch("gcloud.taskflow3.domains.callback.redis_lock", acquired_lock)
    @patch("gcloud.utils.validate.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("93.184.216.34", 0))])
    def test_callback_pins_resolved_ip_with_single_dns_lookup(self, lookup):
        callbacker, _record = self.build_callbacker()
        mounted_adapters = []

        def fake_request(session_self, *args, **kwargs):
            mounted_adapters.append(session_self.adapters.get("https://"))
            response = Response()
            response.status_code = 200
            return response

        with patch("gcloud.utils.validate.requests.Session.request", autospec=True, side_effect=fake_request):
            self.assertTrue(callbacker.callback())

        lookup.assert_called_once()
        self.assertEqual(len(mounted_adapters), 1)
        self.assertIsInstance(mounted_adapters[0], PinnedAddressHTTPAdapter)
        self.assertEqual(mounted_adapters[0].resolved_ip, "93.184.216.34")
        self.assertEqual(mounted_adapters[0].original_hostname, "callback.example.net")
