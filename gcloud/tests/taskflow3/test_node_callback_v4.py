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
import time
from types import SimpleNamespace

from bamboo_engine import states as bamboo_engine_states
from cryptography.fernet import Fernet
from django.test import RequestFactory, SimpleTestCase
from mock import MagicMock, patch

from gcloud.taskflow3.apis.django.v4.node_callback import node_callback
from pipeline_plugins.components.utils.sites.open.utils import get_node_callback_url


class NodeCallbackUpgradeTest(SimpleTestCase):
    @patch("gcloud.taskflow3.apis.django.v4.node_callback.start_trace")
    @patch("gcloud.taskflow3.apis.django.v4.node_callback.NodeCommandDispatcher")
    @patch("gcloud.taskflow3.apis.django.v4.node_callback.TaskFlowInstance.objects.filter")
    def test_inflight_callbacks_require_the_original_key(self, lookup, dispatcher, trace):
        key = Fernet.generate_key()
        with self.settings(CALLBACK_KEY=key):
            url = get_node_callback_url("root", "node", "version")
            token = url.rstrip("/").rsplit("/", 1)[1]
            legacy_token = Fernet(key).encrypt(b"2:node:version").decode()

        lookup.return_value.values.return_value.__getitem__.return_value = {"id": 42, "project_id": 1}
        dispatcher.return_value.dispatch.return_value = {"result": True, "message": "success", "code": 0}
        for issued, task_id in ((token, 42), (legacy_token, None)):
            with self.subTest(task_id=task_id):
                request = RequestFactory().post("/", {"status": 3}, content_type="application/json")
                dispatcher.reset_mock()
                lookup.reset_mock()
                with self.settings(CALLBACK_KEY=Fernet.generate_key(), IAM_VERSION="v3"):
                    self.assertEqual(node_callback(request, issued).status_code, 400)
                lookup.assert_not_called()
                dispatcher.assert_not_called()

                with self.settings(CALLBACK_KEY=key, IAM_VERSION="v3"):
                    response = node_callback(request, issued)
                self.assertTrue(json.loads(response.content)["result"])
                dispatcher.assert_called_once_with(engine_ver=2, node_id="node", taskflow_id=task_id)
                dispatcher.return_value.dispatch.assert_called_once_with(
                    command="callback", operator="", version="version", data={"status": 3}
                )
                if task_id:
                    lookup.assert_called_once_with(pipeline_instance__instance_id="root")
                else:
                    lookup.assert_not_called()


class NodeCallbackV4LogTestCase(SimpleTestCase):
    def test_callback_log_does_not_expose_token_or_payload_values(self):
        callback_key = Fernet.generate_key()
        token = Fernet(callback_key).encrypt(b"2:node_id:node_version").decode()
        secret_value = "do-not-write-this-value-to-log"
        request = RequestFactory().post(
            "/taskflow/api/v4/nodes/callback/{}/".format(token),
            data=json.dumps({"job_instance_id": 1, "status": 3, "secret": secret_value}),
            content_type="application/json",
        )
        dispatcher = MagicMock()
        dispatcher.dispatch.return_value = {"result": True, "message": "success", "code": 0}
        trace_context = MagicMock()

        with self.settings(CALLBACK_KEY=callback_key):
            with patch("gcloud.taskflow3.apis.django.v4.node_callback.NodeCommandDispatcher", return_value=dispatcher):
                with patch("gcloud.taskflow3.apis.django.v4.node_callback.start_trace", return_value=trace_context):
                    with self.assertLogs("root", level="INFO") as captured:
                        response = node_callback(request, token)

        logs = "\n".join(captured.output)
        self.assertEqual(response.status_code, 200)
        self.assertIn("outcome=received", logs)
        self.assertIn("node_id=node_id", logs)
        self.assertIn("node_version=node_version", logs)
        self.assertIn("payload_keys=['job_instance_id', 'secret', 'status']", logs)
        self.assertNotIn(token, logs)
        self.assertNotIn(secret_value, logs)

    def test_expired_callback_token_is_rejected(self):
        callback_key = Fernet.generate_key()
        token = Fernet(callback_key).encrypt_at_time(b"2:node_id:node_version", int(time.time()) - 120).decode()
        request = RequestFactory().post(
            "/taskflow/api/v4/nodes/callback/{}/".format(token),
            data=json.dumps({"status": 3}),
            content_type="application/json",
        )

        with self.settings(CALLBACK_KEY=callback_key, NODE_CALLBACK_TOKEN_TTL=60):
            response = node_callback(request, token)

        self.assertEqual(response.status_code, 400)

    def test_schedule_not_found_does_not_enqueue_retry_when_v2_node_is_terminal(self):
        callback_key = Fernet.generate_key()
        token = Fernet(callback_key).encrypt(b"2:node_id:node_version").decode()
        request = RequestFactory().post(
            "/taskflow/api/v4/nodes/callback/{}/".format(token),
            data=json.dumps({"status": 3}),
            content_type="application/json",
        )
        dispatcher = MagicMock()
        dispatcher.dispatch.return_value = {
            "result": False,
            "message": "Schedule matching query does not exist.",
            "code": 3599999,
        }
        trace_context = MagicMock()

        for terminal_state in (
            bamboo_engine_states.FINISHED,
            bamboo_engine_states.FAILED,
            bamboo_engine_states.REVOKED,
        ):
            with self.subTest(terminal_state=terminal_state):
                runtime = MagicMock()
                runtime.get_state_or_none.return_value = SimpleNamespace(name=terminal_state, version="node_version")
                with self.settings(CALLBACK_KEY=callback_key):
                    with patch("gcloud.taskflow3.apis.django.v4.node_callback.env.NODE_CALLBACK_RETRY_TIMES", 1):
                        with patch("gcloud.taskflow3.apis.django.v4.node_callback.time.sleep"):
                            with patch(
                                "gcloud.taskflow3.apis.django.v4.node_callback.NodeCommandDispatcher",
                                return_value=dispatcher,
                            ):
                                with patch(
                                    "gcloud.taskflow3.apis.django.v4.node_callback.start_trace",
                                    return_value=trace_context,
                                ):
                                    with patch(
                                        "gcloud.taskflow3.apis.django.v4.node_callback.BambooDjangoRuntime",
                                        return_value=runtime,
                                    ):
                                        with patch(
                                            "gcloud.taskflow3.apis.django.v4.node_callback."
                                            "async_node_callback_retry.apply_async"
                                        ) as mock_retry:
                                            response = node_callback(request, token)

                self.assertEqual(response.status_code, 200)
                mock_retry.assert_not_called()

    def test_schedule_not_found_enqueues_retry_when_v2_node_is_running(self):
        callback_key = Fernet.generate_key()
        token = Fernet(callback_key).encrypt(b"2:node_id:node_version").decode()
        request = RequestFactory().post(
            "/taskflow/api/v4/nodes/callback/{}/".format(token),
            data=json.dumps({"status": 3}),
            content_type="application/json",
        )
        dispatcher = MagicMock()
        dispatcher.dispatch.return_value = {
            "result": False,
            "message": "Schedule matching query does not exist.",
            "code": 3599999,
        }
        runtime = MagicMock()
        runtime.get_state_or_none.return_value = SimpleNamespace(
            name=bamboo_engine_states.RUNNING, version="node_version"
        )
        trace_context = MagicMock()

        with self.settings(CALLBACK_KEY=callback_key):
            with patch("gcloud.taskflow3.apis.django.v4.node_callback.env.NODE_CALLBACK_RETRY_TIMES", 1):
                with patch("gcloud.taskflow3.apis.django.v4.node_callback.time.sleep"):
                    with patch(
                        "gcloud.taskflow3.apis.django.v4.node_callback.NodeCommandDispatcher",
                        return_value=dispatcher,
                    ):
                        with patch(
                            "gcloud.taskflow3.apis.django.v4.node_callback.start_trace",
                            return_value=trace_context,
                        ):
                            with patch(
                                "gcloud.taskflow3.apis.django.v4.node_callback.BambooDjangoRuntime",
                                return_value=runtime,
                            ):
                                with patch(
                                    "gcloud.taskflow3.apis.django.v4.node_callback."
                                    "async_node_callback_retry.apply_async"
                                ) as mock_retry:
                                    response = node_callback(request, token)

        self.assertEqual(response.status_code, 200)
        mock_retry.assert_called_once()
