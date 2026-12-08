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


按节点执行读取插件实时输出和 AIDev 思考消息。
"""

import json
import logging
import re
import time
from threading import BoundedSemaphore

import requests
from bamboo_engine import api as bamboo_engine_api
from bamboo_engine import states as bamboo_engine_states
from django.http import JsonResponse, StreamingHttpResponse
from pipeline.eri.runtime import BambooDjangoRuntime

from gcloud.taskflow3.models import TaskFlowInstance
from plugin_service import env
from plugin_service.exceptions import PluginServiceException
from plugin_service.plugin_client import PluginServiceApiClient
from plugin_service.utils import node_execution_id, output_stream_capability

logger = logging.getLogger("root")
TERMINAL_STATES = {bamboo_engine_states.FINISHED, bamboo_engine_states.FAILED}
TRACE_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")
READY_WAIT = 20
MAX_DURATION = 30 * 60
PREVIEW_REQUEST_OPTIONS = {"timeout": (2, 3), "retry": False, "allow_redirects": False}
# Leave threads available for regular requests in the default 10-thread Web worker.
_stream_slots = BoundedSemaphore(3)


class ExecutionPreviewUnavailable(Exception):
    """The current attempt has no usable answer preview."""


def is_enabled():
    return env.ENABLE_NODE_ANSWER_STREAM


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")


def _node_component_code(task, node_id, subprocess_stack):
    tree = task.pipeline_instance.execution_data
    try:
        for subprocess_id in subprocess_stack:
            tree = tree["activities"][subprocess_id]["pipeline"]
        node = tree["activities"][node_id]
    except (KeyError, TypeError):
        raise ExecutionPreviewUnavailable("node_not_found")
    return (node.get("component") or {}).get("code") if node.get("type") == "ServiceActivity" else None


def locate_execution(task, node_id, subprocess_stack, loop, version, *, stream):
    if task.engine_ver != 2:
        raise ExecutionPreviewUnavailable("engine_not_supported")
    if not task.has_node(node_id) or _node_component_code(task, node_id, subprocess_stack) != "remote_plugin":
        raise ExecutionPreviewUnavailable("node_not_found")

    runtime = BambooDjangoRuntime()
    states = bamboo_engine_api.get_children_states(runtime=runtime, node_id=node_id)
    state = (states.data or {}).get(node_id) if states.result else None
    if not version or not loop or not state or state.get("version") != version or str(state.get("loop")) != str(loop):
        raise ExecutionPreviewUnavailable("execution_changed")

    running = state["state"] == bamboo_engine_states.RUNNING
    if not ((stream and running) or state["state"] in TERMINAL_STATES):
        raise ExecutionPreviewUnavailable("not_ready" if running else "unsupported")

    result = bamboo_engine_api.get_execution_data(runtime=runtime, node_id=node_id)
    execution = result.data if result.result else {}
    inputs = execution.get("inputs") or {}
    trace_id = (execution.get("outputs") or {}).get("trace_id")
    if not inputs.get("plugin_code") or not inputs.get("plugin_version") or not trace_id:
        raise ExecutionPreviewUnavailable("not_ready" if running else "unsupported")
    if not isinstance(trace_id, str) or not TRACE_ID_PATTERN.fullmatch(trace_id):
        raise ExecutionPreviewUnavailable("unsupported")
    return inputs["plugin_code"], inputs["plugin_version"], trace_id, node_execution_id(node_id, version, loop)


def _request_execution_preview(target, *, stream, tenant_id):
    plugin_code, version, trace_id, execution_id = target
    client = PluginServiceApiClient(plugin_code, tenant_id=tenant_id, request_options=PREVIEW_REQUEST_OPTIONS)
    with client.get_detail_response(version, **PREVIEW_REQUEST_OPTIONS) as response:
        if response.status_code != 200:
            raise ExecutionPreviewUnavailable(_reason(response))
        detail = response.json()
    data = detail.get("data") if isinstance(detail, dict) and detail.get("result") else None
    if output_stream_capability(data).get("protocol") != env.ANSWER_STREAM_PROTOCOL:
        raise ExecutionPreviewUnavailable("unsupported")
    if stream:
        return client.get_execution_output_stream(trace_id, execution_id)
    return client.get_execution_reasoning(trace_id, execution_id)


def _reason(response):
    if response.status_code == 429:
        return "busy"
    if response.status_code >= 500:
        return "upstream_error"
    if response.status_code == 409:
        try:
            payload = response.json()
        except ValueError:
            return "unsupported"
        if not isinstance(payload, dict):
            return "unsupported"
        reason = payload.get("reason")
        error = payload.get("error")
        if isinstance(error, dict) and isinstance(error.get("data"), dict):
            reason = error["data"].get("reason", reason)
        if reason in ("execution_mismatch", "not_ready"):
            return "not_ready"
    return "unsupported"


def answer_events(task, node_id, subprocess_stack, loop, version, *, tenant_id, clock=time.monotonic, sleep=time.sleep):
    started = clock()
    while True:
        try:
            target = locate_execution(task, node_id, subprocess_stack, loop, version, stream=True)
            with _request_execution_preview(target, stream=True, tenant_id=tenant_id) as response:
                if response.status_code != 200:
                    raise ExecutionPreviewUnavailable(_reason(response))
                if "text/event-stream" not in response.headers.get("Content-Type", "").lower():
                    raise ExecutionPreviewUnavailable("unsupported")
                try:
                    for chunk in response.iter_content(chunk_size=None):
                        if chunk:
                            yield chunk
                        if clock() - started >= MAX_DURATION:
                            yield sse("end", {"reason": "timeout"})
                            return
                except requests.RequestException:
                    logger.warning("Plugin answer stream was interrupted", exc_info=True)
                    yield sse("end", {"reason": "upstream_error"})
                return
        except ExecutionPreviewUnavailable as exc:
            reason = str(exc)
            if reason != "not_ready" or clock() - started >= READY_WAIT:
                event = "end" if reason in {"busy", "not_ready", "upstream_error"} else "unsupported"
                yield sse(event, {"reason": reason})
                return
        except (PluginServiceException, requests.RequestException, ValueError):
            logger.warning("Unable to connect to plugin answer stream", exc_info=True)
            yield sse("end", {"reason": "upstream_error"})
            return
        yield b": waiting\n\n"
        sleep(1)


def _resolve_request(project_id, query, tenant_id):
    try:
        task = TaskFlowInstance.objects.get(
            pk=query["instance_id"], project_id=project_id, project__tenant_id=tenant_id
        )
    except TaskFlowInstance.DoesNotExist:
        raise ExecutionPreviewUnavailable("node_not_found")
    return (
        task,
        query["node_id"],
        json.loads(query.get("subprocess_stack", "[]")),
        query.get("loop"),
        query.get("version"),
    )


def _limited_answer_events(project_id, query, tenant_id):
    if not is_enabled():
        yield sse("unsupported", {"reason": "disabled"})
        return
    if not _stream_slots.acquire(blocking=False):
        yield sse("end", {"reason": "busy"})
        return
    try:
        yield from answer_events(*_resolve_request(project_id, query, tenant_id), tenant_id=tenant_id)
    except ExecutionPreviewUnavailable as exc:
        yield sse("unsupported", {"reason": str(exc)})
    finally:
        _stream_slots.release()


def output_stream_response(project_id, query, *, tenant_id):
    response = StreamingHttpResponse(
        _limited_answer_events(project_id, query, tenant_id), content_type="text/event-stream; charset=utf-8"
    )
    response["Cache-Control"] = "no-store"
    response["X-Accel-Buffering"] = "no"
    return response


def reasoning_response(project_id, query, *, tenant_id):
    try:
        if not is_enabled():
            raise ExecutionPreviewUnavailable("disabled")
        target = locate_execution(*_resolve_request(project_id, query, tenant_id), stream=False)
        with _request_execution_preview(target, stream=False, tenant_id=tenant_id) as response:
            if response.status_code != 200:
                raise ExecutionPreviewUnavailable(_reason(response))
            payload = response.json()
            messages = payload["data"]["messages"]
            if not payload["result"] or not isinstance(messages, list):
                raise ExecutionPreviewUnavailable("unsupported")
    except ExecutionPreviewUnavailable as exc:
        return JsonResponse({"result": False, "reason": str(exc)})
    except (PluginServiceException, requests.RequestException, ValueError, KeyError, TypeError):
        logger.warning("Unable to load plugin execution reasoning", exc_info=True)
        return JsonResponse({"result": False, "reason": "upstream_error"})
    response = JsonResponse({"result": True, "data": {"messages": messages}})
    response["Cache-Control"] = "no-store"
    return response
