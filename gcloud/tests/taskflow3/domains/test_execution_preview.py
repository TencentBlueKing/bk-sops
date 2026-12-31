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
from inspect import unwrap
from threading import BoundedSemaphore
from types import SimpleNamespace
from unittest import TestCase, mock

from bamboo_engine import states
from django.urls import resolve

from gcloud.taskflow3.apis.django import api
from gcloud.taskflow3.domains import execution_preview


class ExecutionPreviewTestCase(TestCase):
    def setUp(self):
        execution_preview._preview_detail_cache.clear()
        self.addCleanup(execution_preview._preview_detail_cache.clear)
        activities = {"n1": {"type": "ServiceActivity", "component": {"code": "remote_plugin"}}}
        self.task = SimpleNamespace(
            engine_ver=2,
            pipeline_instance=SimpleNamespace(execution_data={"activities": activities}),
        )
        self.query = {"instance_id": "7", "node_id": "n1", "loop": "1", "version": "next"}
        self.state = {"n1": {"state": states.RUNNING, "loop": 1, "version": "next"}}
        self.data = {"inputs": {"plugin_code": "ai", "plugin_version": "2.0"}, "outputs": {"trace_id": "trace"}}
        for patch in (
            mock.patch.object(execution_preview, "BambooDjangoRuntime"),
            mock.patch.object(
                execution_preview.bamboo_engine_api,
                "get_children_states",
                return_value=SimpleNamespace(result=True, data=self.state),
            ),
            mock.patch.object(
                execution_preview.bamboo_engine_api,
                "get_execution_data",
                return_value=SimpleNamespace(result=True, data=self.data),
            ),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def _request(query, tenant_id="tenant-a"):
        return SimpleNamespace(GET=query, META={}, user=SimpleNamespace(tenant_id=tenant_id))

    def test_locates_current_attempt(self):
        target = execution_preview.locate_execution("n1", "1", "next", stream=True)
        self.assertEqual(target, ("ai", "2.0", "trace", "n1:next:1"))

    def test_stale_or_missing_version_does_not_resolve(self):
        for version in ("old", None):
            with self.assertRaisesRegex(execution_preview.ExecutionPreviewUnavailable, "execution_changed"):
                execution_preview.locate_execution("n1", "1", version, stream=True)

    def test_reasoning_requires_terminal_attempt(self):
        with self.assertRaisesRegex(execution_preview.ExecutionPreviewUnavailable, "not_ready"):
            execution_preview.locate_execution("n1", "1", "next", stream=False)
        self.state["n1"]["state"] = states.FINISHED
        target = execution_preview.locate_execution("n1", "1", "next", stream=False)
        self.assertEqual(target[-1], "n1:next:1")

    def test_reasoning_unavailable_reason_uses_aidev_error_envelope(self):
        response = mock.Mock(status_code=409)
        response.json.return_value = {"error": {"data": {"reason": "not_ready"}}}
        self.assertEqual(execution_preview._reason(response), "not_ready")

    @mock.patch.object(execution_preview.time, "sleep", new=mock.Mock())
    def test_retries_a_trace_from_a_previous_attempt_and_closes_responses(self):
        stale = mock.MagicMock(status_code=409)
        stale.__enter__.return_value = stale
        stale.json.return_value = {"reason": "execution_mismatch"}
        ready = mock.MagicMock(status_code=200, headers={"Content-Type": "text/event-stream; charset=utf-8"})
        ready.__enter__.return_value = ready
        ready.iter_content.return_value = iter([b"event: ready\ndata: {}\n\n"])
        with mock.patch.object(execution_preview, "_request_execution_preview", side_effect=[stale, ready]) as upstream:
            events = execution_preview.iter_output_stream("n1", "1", "next", tenant_id="tenant-a")
            self.assertEqual(list(events), [b": waiting\n\n", b"event: ready\ndata: {}\n\n"])
        self.assertEqual(upstream.call_count, 2)
        for call in upstream.call_args_list:
            self.assertEqual(call.kwargs["tenant_id"], "tenant-a")
        stale.__exit__.assert_called_once_with(mock.ANY, mock.ANY, mock.ANY)
        ready.__exit__.assert_called_once_with(None, None, None)

    def test_legacy_plugin_without_capability_is_not_called(self):
        with mock.patch.object(execution_preview, "PluginServiceApiClient") as client:
            response = client.return_value.get_detail_response.return_value.__enter__.return_value
            response.status_code = 200
            response.json.return_value = {"result": True, "data": {}}
            for stream in (True, False):
                with self.assertRaisesRegex(execution_preview.ExecutionPreviewUnavailable, "unsupported"):
                    execution_preview._request_execution_preview(
                        ("ai", "2.0", "trace", "n1:next:1"), stream=stream, tenant_id="tenant-a"
                    )
        client.assert_called_once()
        client.return_value.get_execution_output_stream.assert_not_called()
        client.return_value.get_execution_reasoning.assert_not_called()

    def test_reasoning_reads_messages_through_the_execution_reasoning_api(self):
        self.state["n1"]["state"] = states.FINISHED
        target = ("n1", "1", "next")
        with mock.patch.object(execution_preview.env, "ENABLE_NODE_EXECUTION_PREVIEW", True), mock.patch.object(
            execution_preview, "_resolve_request", return_value=target
        ), mock.patch.object(execution_preview, "PluginServiceApiClient") as client:
            detail = client.return_value.get_detail_response.return_value.__enter__.return_value
            detail.status_code = 200
            detail.json.return_value = {
                "result": True,
                "data": {"output_stream": {"protocol": "agui-sse-v1"}},
            }
            messages = [{"role": "reasoning", "content": ["核对结果"]}]
            reasoning = client.return_value.get_execution_reasoning.return_value.__enter__.return_value
            reasoning.status_code = 200
            reasoning.json.return_value = {"result": True, "data": {"messages": messages}}
            response = unwrap(api.reasoning)(self._request({}), 3)
        self.assertEqual(json.loads(response.content), {"result": True, "data": {"messages": messages}})
        self.assertEqual(response["Cache-Control"], "no-store")
        client.return_value.get_execution_reasoning.assert_called_once_with("trace", "n1:next:1")
        client.return_value.get_execution_output_stream.assert_not_called()

    def test_disabled_reasoning_keeps_the_error_response(self):
        with mock.patch.object(execution_preview.env, "ENABLE_NODE_EXECUTION_PREVIEW", False):
            response = unwrap(api.reasoning)(self._request({}), 3)
        self.assertEqual(json.loads(response.content), {"result": False, "reason": "disabled"})

    def test_preview_connection_limit_releases_slot_on_disconnect(self):
        with mock.patch.object(execution_preview.env, "ENABLE_NODE_EXECUTION_PREVIEW", True), mock.patch.object(
            execution_preview, "_stream_slots", BoundedSemaphore(1)
        ), mock.patch.object(execution_preview, "_resolve_request", return_value=()), mock.patch.object(
            execution_preview, "iter_output_stream", side_effect=lambda *args, **kwargs: iter([b"event: ready\n\n"])
        ):
            first = unwrap(api.output_stream)(self._request({}), 3)
            self.assertEqual(first["Content-Type"], "text/event-stream; charset=utf-8")
            self.assertEqual(first["Cache-Control"], "no-store")
            self.assertEqual(first["X-Accel-Buffering"], "no")
            self.assertEqual(next(iter(first.streaming_content)), b"event: ready\n\n")
            overflow = unwrap(api.output_stream)(self._request({}), 3)
            self.assertIn(b'"reason": "busy"', b"".join(overflow.streaming_content))
            first.close()
            next_response = unwrap(api.output_stream)(self._request({}), 3)
            self.assertEqual(b"".join(next_response.streaming_content), b"event: ready\n\n")

    def test_preview_metadata_requests_use_a_short_timeout_and_no_retries(self):
        with mock.patch.object(execution_preview, "PluginServiceApiClient") as client:
            response = client.return_value.get_detail_response.return_value.__enter__.return_value
            response.status_code = 200
            response.json.return_value = {
                "result": True,
                "data": {"output_stream": {"protocol": "agui-sse-v1"}},
            }
            execution_preview._request_execution_preview(
                ("ai", "2.0", "trace", "n1:next:1"), stream=True, tenant_id="tenant-a"
            )
        options = {"timeout": (2, 3), "retry": False, "allow_redirects": False}
        client.assert_called_once_with("ai", tenant_id="tenant-a", request_options=options)
        client.return_value.get_detail_response.assert_called_once_with("2.0", **options)
        client.return_value.get_execution_output_stream.assert_called_once_with("trace", "n1:next:1", after_sequence=0)

    def test_transient_plugin_detail_http_errors_are_retryable(self):
        for status, reason in ((429, "busy"), (503, "upstream_error")):
            with self.subTest(status=status), mock.patch.object(execution_preview, "PluginServiceApiClient") as client:
                response = client.return_value.get_detail_response.return_value.__enter__.return_value
                response.status_code = status
                expected = execution_preview.sse("end", {"reason": reason})
                self.assertEqual(
                    list(execution_preview.iter_output_stream("n1", "1", "next", tenant_id="tenant-a")),
                    [expected],
                )
                client.return_value.get_execution_output_stream.assert_not_called()

    def test_bounded_paas_lookup_passes_options_to_requests(self):
        url = "https://paas.test/system/bk_plugins/ai"
        options = {"timeout": (2, 3), "retry": False, "allow_redirects": False}
        client = execution_preview.PluginServiceApiClient
        with mock.patch.object(client, "_prepare_paas_api_request", return_value=(url, {})), mock.patch(
            "plugin_service.plugin_client.requests.get", return_value=mock.Mock(status_code=200)
        ) as request:
            client.get_paas_plugin_info("ai", environment="prod", request_options=options)
        request.assert_called_once_with(url, params={}, headers={}, timeout=(2, 3), allow_redirects=False)

    def test_stream_resolves_task_in_the_authenticated_tenant(self):
        query = {"instance_id": "7", "node_id": "n1"}
        with mock.patch.object(execution_preview.env, "ENABLE_NODE_EXECUTION_PREVIEW", True), mock.patch.object(
            execution_preview.TaskFlowInstance.objects,
            "get",
            side_effect=execution_preview.TaskFlowInstance.DoesNotExist,
        ) as get_task, mock.patch.object(execution_preview, "_request_execution_preview") as upstream:
            response = unwrap(api.output_stream)(self._request(query, tenant_id="tenant-b"), 3)
            self.assertIn(b'"reason": "node_not_found"', b"".join(response.streaming_content))
        get_task.assert_called_once_with(pk="7", project_id=3, project__tenant_id="tenant-b")
        upstream.assert_not_called()

    def test_normal_routes_use_the_preview_views(self):
        for operation in ("output_stream", "reasoning"):
            match = resolve(f"/taskflow/api/nodes/{operation}/3/")
            self.assertEqual(match.func.__name__, operation)
            self.assertEqual(match.kwargs, {"project_id": "3"})

    def test_plugin_client_uses_the_gateway_and_disallows_redirects(self):
        client = object.__new__(execution_preview.PluginServiceApiClient)
        client.plugin_apigw_name = "ai"
        client.tenant_id = "tenant-a"
        for method, stream, path, accept, read_timeout in (
            (client.get_execution_output_stream, True, "bk_plugin/stream/trace", "text/event-stream", 60),
            (
                client.get_execution_reasoning,
                False,
                "bk_plugin/openapi/agent/execution/trace/reasoning/",
                "application/json",
                5,
            ),
        ):
            with self.subTest(stream=stream):
                with mock.patch.multiple(
                    "plugin_service.plugin_client.env",
                    PLUGIN_APIGW_API_HOST_FORMAT="https://{}.gateway.test",
                    APIGW_ENVIRONMENT="stage",
                    PLUGIN_SERVICE_APIGW_APP_CODE="sops",
                    PLUGIN_SERVICE_APIGW_APP_SECRET="unit-test",
                ), mock.patch("plugin_service.plugin_client.requests.get") as request:
                    method("trace", "n1:next:1")
                request.assert_called_once_with(
                    f"https://ai.gateway.test/stage/{path}",
                    headers={
                        "X-Bkapi-Authorization": json.dumps({"bk_app_code": "sops", "bk_app_secret": "unit-test"}),
                        "Content-Type": "application/json",
                        "X-Bk-Tenant-Id": "tenant-a",
                        "Accept": accept,
                    },
                    params={"node_execution_id": "n1:next:1"},
                    stream=stream,
                    timeout=(5, read_timeout),
                    allow_redirects=False,
                )

    def test_plugin_client_forwards_after_sequence_for_stream_resume(self):
        client = object.__new__(execution_preview.PluginServiceApiClient)
        client.plugin_apigw_name = "ai"
        client.tenant_id = "tenant-a"
        with mock.patch.multiple(
            "plugin_service.plugin_client.env",
            PLUGIN_APIGW_API_HOST_FORMAT="https://{}.gateway.test",
            APIGW_ENVIRONMENT="stage",
            PLUGIN_SERVICE_APIGW_APP_CODE="sops",
            PLUGIN_SERVICE_APIGW_APP_SECRET="unit-test",
        ), mock.patch("plugin_service.plugin_client.requests.get") as request:
            client.get_execution_output_stream("trace", "n1:next:1", after_sequence=42)
        request.assert_called_once_with(
            "https://ai.gateway.test/stage/bk_plugin/stream/trace",
            headers={
                "X-Bkapi-Authorization": json.dumps({"bk_app_code": "sops", "bk_app_secret": "unit-test"}),
                "Content-Type": "application/json",
                "X-Bk-Tenant-Id": "tenant-a",
                "Accept": "text/event-stream",
            },
            params={"node_execution_id": "n1:next:1", "after_sequence": "42"},
            stream=True,
            timeout=(5, 60),
            allow_redirects=False,
        )

    def test_output_stream_forwards_last_event_id_and_releases_db_connections(self):
        ready = mock.MagicMock(status_code=200, headers={"Content-Type": "text/event-stream; charset=utf-8"})
        ready.__enter__.return_value = ready
        ready.iter_content.return_value = iter([b"event: ready\ndata: {}\n\n"])
        req = SimpleNamespace(
            GET={"instance_id": "1", "node_id": "n1"},
            META={"HTTP_LAST_EVENT_ID": "17"},
            user=SimpleNamespace(tenant_id="tenant-a"),
        )
        with mock.patch.object(execution_preview.env, "ENABLE_NODE_EXECUTION_PREVIEW", True), mock.patch.object(
            execution_preview, "_resolve_request", return_value=("n1", "1", "next")
        ), mock.patch.object(
            execution_preview, "_request_execution_preview", return_value=ready
        ) as upstream, mock.patch.object(
            execution_preview, "_close_idle_connections"
        ) as close_idle:
            response = unwrap(api.output_stream)(req, 3)
            self.assertEqual(list(response.streaming_content), [b"event: ready\ndata: {}\n\n"])
        upstream.assert_called_once_with(
            ("ai", "2.0", "trace", "n1:next:1"), stream=True, tenant_id="tenant-a", after_sequence=17
        )
        self.assertGreaterEqual(close_idle.call_count, 2)

    def test_output_stream_prefers_valid_last_event_id_over_original_query(self):
        query = dict(self.query, after_sequence="1")
        with mock.patch.object(execution_preview.env, "ENABLE_NODE_EXECUTION_PREVIEW", True), mock.patch.object(
            execution_preview, "_resolve_request", return_value=("n1", "1", "next")
        ), mock.patch.object(execution_preview, "iter_output_stream", return_value=[]) as stream:
            for header, expected in (("2", 2), ("invalid", 1), ("0", 1), (None, 1)):
                with self.subTest(header=header):
                    stream.reset_mock()
                    list(
                        execution_preview.iter_node_output_stream(3, query, tenant_id="tenant-a", last_event_id=header)
                    )
                    stream.assert_called_once_with("n1", "1", "next", tenant_id="tenant-a", after_sequence=expected)

    def test_preview_detail_cache_is_scoped_and_expires(self):
        with mock.patch.object(execution_preview, "PluginServiceApiClient") as client:
            detail = client.return_value.get_detail_response.return_value.__enter__.return_value
            detail.status_code = 200
            detail.json.return_value = {"result": True, "data": {"output_stream": {"protocol": "agui-sse-v1"}}}
            for _ in range(2):
                self.assertIs(
                    execution_preview._get_preview_client("ai", "2.0", tenant_id="tenant-a"), client.return_value
                )
            client.assert_called_once_with(
                "ai", tenant_id="tenant-a", request_options=execution_preview.PREVIEW_REQUEST_OPTIONS
            )
            execution_preview._get_preview_client("ai", "2.1", tenant_id="tenant-a")
            execution_preview._get_preview_client("ai", "2.0", tenant_id="tenant-b")
            cache = execution_preview._preview_detail_cache
            cache.expire(cache.timer() + 61)
            execution_preview._get_preview_client("ai", "2.0", tenant_id="tenant-a")
            self.assertEqual(client.call_count, 4)

    def test_failed_detail_is_not_cached_as_unsupported(self):
        with mock.patch.object(execution_preview, "PluginServiceApiClient") as client:
            detail = client.return_value.get_detail_response.return_value.__enter__.return_value
            detail.status_code = 200
            detail.json.side_effect = [
                {"result": False, "message": "temporarily unavailable"},
                {"result": True, "data": {"output_stream": {"protocol": "agui-sse-v1"}}},
            ]
            with self.assertRaisesRegex(execution_preview.ExecutionPreviewUnavailable, "upstream_error"):
                execution_preview._get_preview_client("ai", "2.0", tenant_id="tenant-a")
            self.assertIs(execution_preview._get_preview_client("ai", "2.0", tenant_id="tenant-a"), client.return_value)

    @mock.patch.object(execution_preview.env, "ENABLE_NODE_EXECUTION_PREVIEW", True)
    def test_wait_checks_task_once_and_revalidates_attempt(self):
        self.data["outputs"] = {}
        activities = mock.MagicMock()
        activities.__getitem__.return_value = self.task.pipeline_instance.execution_data["activities"]["n1"]
        self.task.pipeline_instance.execution_data["activities"] = activities
        with mock.patch.object(
            execution_preview.TaskFlowInstance.objects, "get", return_value=self.task
        ) as get_task, mock.patch.object(execution_preview.time, "sleep"), mock.patch.object(
            execution_preview, "_request_execution_preview"
        ) as upstream:
            events = execution_preview.iter_node_output_stream(3, self.query, tenant_id="tenant-a")
            self.assertEqual(next(events), b": waiting\n\n")
            self.state["n1"]["version"] = "retry"
            self.assertIn(b"execution_changed", b"".join(events))
        get_task.assert_called_once()
        activities.__getitem__.assert_called_once_with("n1")
        self.assertEqual(execution_preview.bamboo_engine_api.get_children_states.call_count, 2)
        execution_preview.bamboo_engine_api.get_execution_data.assert_called_once()
        upstream.assert_not_called()

    def test_validates_node_in_requested_subprocess(self):
        snapshot = self.task.pipeline_instance.execution_data
        self.task.pipeline_instance.execution_data = {
            "activities": {"sub": {"type": "SubProcess", "pipeline": snapshot}}
        }
        with mock.patch.object(execution_preview.TaskFlowInstance.objects, "get", return_value=self.task):
            with self.assertRaisesRegex(execution_preview.ExecutionPreviewUnavailable, "node_not_found"):
                execution_preview._resolve_request(3, self.query, tenant_id="tenant-a")
            self.query["subprocess_stack"] = '["sub"]'
            self.assertEqual(
                execution_preview._resolve_request(3, self.query, tenant_id="tenant-a"), ("n1", "1", "next")
            )
            snapshot["activities"]["n1"]["component"]["code"] = "other"
            with self.assertRaisesRegex(execution_preview.ExecutionPreviewUnavailable, "node_not_found"):
                execution_preview._resolve_request(3, self.query, tenant_id="tenant-a")
