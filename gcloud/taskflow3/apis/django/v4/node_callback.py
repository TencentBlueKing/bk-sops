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
import logging
import time
import traceback

from bamboo_engine import states as bamboo_engine_states
from blueapps.account.decorators import login_exempt
from cryptography.fernet import Fernet
from django.conf import settings
from django.http import JsonResponse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from pipeline.eri.runtime import BambooDjangoRuntime

import env
from gcloud.core.trace import CallFrom, start_trace
from gcloud.plugin_gateway.models import PluginGatewayRun
from gcloud.plugin_gateway.tasks import callback_plugin_gateway_run
from gcloud.taskflow3.celery.tasks import (
    async_node_callback_retry,
    get_callback_error_reason,
    is_schedule_not_found_error,
    is_sleep_process_error,
)
from gcloud.taskflow3.domains.dispatchers import NodeCommandDispatcher
from gcloud.taskflow3.models import EngineConfig, TaskFlowInstance

logger = logging.getLogger("root")

TERMINAL_NODE_STATES = {
    bamboo_engine_states.FINISHED,
    bamboo_engine_states.FAILED,
    bamboo_engine_states.REVOKED,
}


def _is_v2_node_terminal(engine_ver, node_id):
    if engine_ver != EngineConfig.ENGINE_VER_V2:
        return False
    try:
        current_state = BambooDjangoRuntime().get_state_or_none(node_id)
    except Exception:
        logger.warning(
            "[node_callback] outcome=state_lookup_failed engine_ver=%s node_id=%s",
            engine_ver,
            node_id,
        )
        return False
    return current_state is not None and current_state.name in TERMINAL_NODE_STATES


@login_exempt
@csrf_exempt
@require_POST
def node_callback(request, token):
    try:
        f = Fernet(settings.CALLBACK_KEY)
        back_load = f.decrypt(bytes(token, encoding="utf8"), ttl=settings.NODE_CALLBACK_TOKEN_TTL).decode().split(":")

        # 不带 root_pipeline_id 的回调 payload
        if len(back_load) == 3:
            root_pipeline_id, engine_ver, node_id, node_version = None, int(back_load[0]), back_load[1], back_load[2]

        # 携带了 root_pipeline_id 的回调 payload
        elif len(back_load) == 4:
            root_pipeline_id, engine_ver, node_id, node_version = (
                back_load[0],
                int(back_load[1]),
                back_load[2],
                back_load[3],
            )
        else:
            logger.error("invalid backload: %s" % back_load)
            return JsonResponse({"result": False, "message": "invalid token"}, status=400)
    except Exception:
        logger.warning("[node_callback] outcome=invalid_token")
        return JsonResponse({"result": False, "message": "invalid token"}, status=400)

    try:
        callback_data = json.loads(request.body)
    except Exception:
        message = _(f"节点回调失败: 无效的请求, 请重试. 如持续失败可联系管理员处理. {traceback.format_exc()} | node_callback")
        logger.error(message)
        return JsonResponse({"result": False, "message": message}, status=400)

    if settings.PLUGIN_GATEWAY_ENABLE and root_pipeline_id and root_pipeline_id == node_id:
        plugin_run = PluginGatewayRun.objects.filter(open_plugin_run_id=root_pipeline_id).only("run_status").first()
        if plugin_run is not None:
            if plugin_run.run_status in PluginGatewayRun.Status.TERMINAL:
                logger.info(
                    "[node_callback] skip plugin gateway callback, run already terminal run=%s status=%s",
                    root_pipeline_id,
                    plugin_run.run_status,
                )
                return JsonResponse({"result": True, "message": "already finished"})
            logger.info("[node_callback] route plugin gateway callback run=%s", root_pipeline_id)
            callback_plugin_gateway_run.apply_async(
                kwargs={"open_plugin_run_id": root_pipeline_id, "callback_data": callback_data},
                queue="open_plugin_callback",
            )
            return JsonResponse({"result": True, "message": "success"})

    taskflow_id = None
    project_id = None
    if root_pipeline_id:
        qs = TaskFlowInstance.objects.filter(pipeline_instance__instance_id=root_pipeline_id).values("id", "project_id")
        if qs.exists():
            taskflow_id = qs[0]["id"]
            project_id = qs[0]["project_id"]

    payload_keys = sorted(callback_data.keys()) if isinstance(callback_data, dict) else []
    logger.info(
        "[node_callback] outcome=received engine_ver={} taskflow_id={} node_id={} node_version={} "
        "payload_keys={}".format(engine_ver, taskflow_id, node_id, node_version, payload_keys)
    )

    dispatchers = NodeCommandDispatcher(engine_ver=engine_ver, node_id=node_id, taskflow_id=taskflow_id)

    # 由于回调方不一定会进行多次回调，这里为了在业务层防止出现不可抗力（网络，DB 问题等）导致失败
    # 增加失败重试机制
    with start_trace("node_callback", propagate=True, project_id=project_id, call_from=CallFrom.WEB.value):
        for i in range(env.NODE_CALLBACK_RETRY_TIMES):
            callback_result = dispatchers.dispatch(
                command="callback", operator="", version=node_version, data=callback_data
            )
            logger.info(
                "[node_callback] outcome=attempt_result engine_ver={} taskflow_id={} node_id={} node_version={} "
                "local_retry_times={} success={} error_reason={} error_code={}".format(
                    engine_ver,
                    taskflow_id,
                    node_id,
                    node_version,
                    i,
                    callback_result.get("result"),
                    get_callback_error_reason(callback_result),
                    callback_result.get("code"),
                )
            )
            if callback_result["result"]:
                break
            # 考虑callback时Process状态还没及时修改为sleep的情况
            time.sleep(1)

    # 如果本地重试后仍然失败，且错误信息中包含 sleep process 或 Schedule 不存在相关错误，则通过 celery 进行异步重试
    is_sleep_error = is_sleep_process_error(callback_result)
    is_schedule_missing = is_schedule_not_found_error(callback_result)
    should_async_retry = not callback_result.get("result") and (is_sleep_error or is_schedule_missing)
    if should_async_retry and is_schedule_missing and _is_v2_node_terminal(engine_ver, node_id):
        logger.info(
            "[node_callback] outcome=async_retry_skipped engine_ver={} taskflow_id={} node_id={} "
            "node_version={} reason=node_already_terminal".format(engine_ver, taskflow_id, node_id, node_version)
        )
        should_async_retry = False

    if should_async_retry:
        error_type = "sleep process" if is_sleep_error else "schedule not found"
        logger.warning(
            "[node_callback] outcome=async_retry_requested engine_ver={} taskflow_id={} node_id={} "
            "node_version={} error_type={} error_reason={} error_code={}".format(
                engine_ver,
                taskflow_id,
                node_id,
                node_version,
                error_type,
                get_callback_error_reason(callback_result),
                callback_result.get("code"),
            )
        )
        try:
            async_node_callback_retry.apply_async(
                kwargs={
                    "engine_ver": engine_ver,
                    "node_id": node_id,
                    "node_version": node_version,
                    "callback_data": callback_data,
                    "taskflow_id": taskflow_id,
                    "project_id": project_id,
                    "retry_times": 0,
                },
                queue="task_callback",
                routing_key="task_callback",
                countdown=env.ASYNC_NODE_CALLBACK_RETRY_INTERVAL,
            )
            logger.info(
                "[node_callback] outcome=async_retry_scheduled engine_ver={} taskflow_id={} node_id={} "
                "node_version={}".format(engine_ver, taskflow_id, node_id, node_version)
            )
        except Exception as e:
            logger.exception(
                "[node_callback] outcome=async_retry_schedule_failed engine_ver={} taskflow_id={} node_id={} "
                "node_version={} error_type={}".format(engine_ver, taskflow_id, node_id, node_version, type(e).__name__)
            )

    return JsonResponse(callback_result)
