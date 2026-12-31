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
import re
import socket
import time

from bamboo_engine import states as bamboo_engine_states
from celery import current_app
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from pipeline.engine.models import PipelineProcess
from pipeline.eri.models import Process, State
from pipeline.eri.runtime import BambooDjangoRuntime

import env
import metrics
from api.ai_sops_agent import AgentRequestType, BKSopsAgentClient
from gcloud.constants import CallbackStatus, TaskCreateMethod
from gcloud.core.task_tenant import resolve_task_tenant
from gcloud.core.trace import CallFrom, start_trace
from gcloud.shortcuts.message import ATOM_FAILED, TASK_FINISHED, CmsiSender, send_task_flow_message
from gcloud.taskflow3.celery.settings import CHILD_EVENT_QUEUE, VERSIONED_RETRY_QUEUE
from gcloud.taskflow3.domains.callback import (
    TaskCallBacker,
    callback_retryable,
    get_callback_error_reason,
    register_child_result,
    save_callback_info,
)
from gcloud.taskflow3.domains.dispatchers.node import NodeCommandDispatcher
from gcloud.taskflow3.domains.node_timeout_strategy import node_timeout_handler
from gcloud.taskflow3.models import (
    AutoRetryNodeStrategy,
    EngineConfig,
    TaskCallBackRecord,
    TaskFlowInstance,
    TaskFlowRelation,
    TimeoutNodeConfig,
    TimeoutNodesRecord,
)
from gcloud.utils import crypto
from gcloud.utils.redis_lock import redis_lock
from gcloud.utils.validate import OutboundCallbackValidator, OutboundRequestValidationError, safe_outbound_request

logger = logging.getLogger("celery")

HOST_NAME = socket.gethostname()


@current_app.task
def send_taskflow_message(task_id, msg_type, node_name="", use_root=False):
    try:
        taskflow = TaskFlowInstance.objects.get(id=task_id)
        if use_root and taskflow.is_child_taskflow:
            logger.info("send_task_flow_message[taskflow_id=%s] is_child_taskflow, try to find root taskflow.", task_id)
            root_task_id = TaskFlowRelation.objects.get(task_id=task_id).root_task_id
            taskflow = TaskFlowInstance.objects.get(id=root_task_id)
            logger.info(
                "send_task_flow_message[taskflow_id=%s] use root taskflow[id=%s] to send message", task_id, root_task_id
            )

        send_task_flow_message(taskflow, msg_type, node_name)
    except Exception as e:
        logger.exception("send_task_flow_message[taskflow_id=%s] send message error: %s" % (task_id, e))
    else:
        logger.info("send_taskflow_message[taskflow_id=%s] task finished" % task_id)


@current_app.task(bind=True)
def prepare_and_start_task(self, task_id, project_id, username, tenant_id=None):
    # 7.2 的在途消息不携带租户，只允许在单租户环境消费。
    tenant_id = resolve_task_tenant(tenant_id)
    try:
        task = TaskFlowInstance.objects.get(id=task_id, project_id=project_id, project__tenant_id=tenant_id)
    except TaskFlowInstance.DoesNotExist:
        logger.exception(
            "[prepare_and_start_task] celery get task for (task_id={}, project_id={}) fail.".format(task_id, project_id)
        )
        return

    with start_trace(
        span_name="prepare_and_start_task",
        propagate=True,
        project_id=task.project.id,
        call_from=CallFrom.BACKEND.value,
    ):
        # Celery 5.2 协议 2 在 Worker 中将自定义消息头展开到 request，直接 apply 则保留 headers。
        starter = self.request.get("sops_start_context") or (self.request.headers or {}).get("sops_start_context")
        tracing = starter and settings.TASK_EXECUTION_TRACE_ENABLED
        if tracing and task.create_method == TaskCreateMethod.APP.value:
            from gcloud.analysis_statistics.trace_context import record_manual_start

            result = task.task_action(
                "start", username, before_run=lambda tree_id: record_manual_start(task, starter, tree_id)
            )
        else:
            result = task.task_action("start", username)
            if tracing and result.get("result"):
                from gcloud.analysis_statistics.trace_context import record_start

                record_start(task, starter)
        logger.info(
            "[prepare_and_start_task] celery start task (task_id={}, project_id={}) result: {}".format(
                task_id, project_id, result
            )
        )


def _ensure_node_can_retry(node_id, engine_ver):
    count = 0
    while count < 3:
        if engine_ver == EngineConfig.ENGINE_VER_V1:
            if PipelineProcess.objects.filter(current_node_id=node_id, is_sleep=True).exists():
                return True
        elif engine_ver == EngineConfig.ENGINE_VER_V2:
            if BambooDjangoRuntime().get_sleep_process_info_with_current_node_id(node_id):
                return True
        else:
            raise ValueError("invalid engine_ver: %s" % engine_ver)

        time.sleep(0.1)
        count += 1

    return False


def _notify_retry_failure(root_id, node_id, version, reason):
    from gcloud.taskflow3.signals.handlers import _send_node_fail_message, send_task_message

    failure = State.objects.filter(
        root_id=root_id, node_id=node_id, version=version, name=bamboo_engine_states.FAILED
    ).first()
    if not failure:
        return
    failed_at = failure.archived_time.timestamp() if failure.archived_time else 0
    if cache.add(f"retry_failed:{root_id}:{node_id}:{version}:{failed_at}", True, timeout=86400):
        _send_node_fail_message(node_id, root_id, version=version, retry_reason=reason)
        send_task_message(pipeline_id=root_id, node_id=node_id, msg_type=ATOM_FAILED)


@current_app.task
@metrics.setup_histogram(metrics.TASKFLOW_NODE_AUTO_RETRY_TASK_DURATION)
def auto_retry_node(
    taskflow_id, root_pipeline_id, node_id, retry_times, engine_ver, version=None, wait_times=0, archived_time=None
):
    # 旧 worker 只接收五个参数。协议 2 把自定义头展开到 request，直接 apply 时保留 headers。
    request = auto_retry_node.request
    source = request.get("sops_auto_retry") or (request.headers or {}).get("sops_auto_retry", {})
    version = source.get("version", version)
    archived_time = source.get("archived_time", archived_time)
    wait_times = source.get("wait_times", wait_times)
    strategy_qs = AutoRetryNodeStrategy.objects.filter(
        root_pipeline_id=root_pipeline_id, node_id=node_id, taskflow_id=taskflow_id
    )
    is_v2 = engine_ver == EngineConfig.ENGINE_VER_V2
    versioned_message = bool(version)
    if is_v2:
        failure = State.objects.filter(root_id=root_pipeline_id, node_id=node_id, name=bamboo_engine_states.FAILED)
        if version:
            failure = failure.filter(version=version)
        current = failure.only("version", "archived_time").first()
        if not current or (archived_time is not None and str(current.archived_time) != archived_time):
            return
        version = current.version
        archived_time = str(current.archived_time)
        failure = failure.filter(version=version, archived_time=current.archived_time)
        failed_at = current.archived_time.timestamp() if current.archived_time else 0
        decision_key = f"auto_retry:{root_pipeline_id}:{node_id}:{version}:{failed_at}"

    # 同一节点的新一轮失败可能先于上次计数写回，持锁后以当前策略为准。
    with redis_lock(settings.redis_inst, f"auto_retry_{root_pipeline_id}_{node_id}") as (acquired, _):
        if not acquired:
            metrics.TASKFLOW_NODE_AUTO_RETRY_LOCK_ACCUIRE_FAIL.labels(hostname=HOST_NAME).inc(1)
        else:
            strategy = strategy_qs.first()
            if is_v2 and not failure.exists():
                return
            if strategy and not versioned_message and strategy.retry_times != retry_times:
                return
            if not strategy or strategy.retry_times >= strategy.max_retry_times:
                if is_v2:
                    _notify_retry_failure(root_pipeline_id, node_id, version, "strategy_exhausted")
                return
            retry_times = strategy.retry_times
            if _ensure_node_can_retry(node_id=node_id, engine_ver=engine_ver):
                dispatcher = NodeCommandDispatcher(engine_ver=engine_ver, node_id=node_id, taskflow_id=taskflow_id)
                try:
                    if is_v2:
                        task = TaskFlowInstance.objects.get(
                            pk=taskflow_id, pipeline_instance__instance_id=root_pipeline_id
                        )
                        if not failure.exists() or not cache.add(decision_key, True, timeout=86400):
                            return
                        if task.is_child_taskflow:
                            result = task._dispatch_child_action(dispatcher, "retry", "system", inputs={})
                        else:
                            result = dispatcher.dispatch(command="retry", operator="system", inputs={})
                    else:
                        result = dispatcher.dispatch(command="retry", operator="system", inputs={})
                except Exception:
                    logger.exception(
                        "auto retry outcome unknown task=%s node=%s version=%s", taskflow_id, node_id, version
                    )
                    result = None
                if result and result.get("result"):
                    strategy_qs.filter(retry_times=retry_times).update(retry_times=retry_times + 1)
                else:
                    logger.error(
                        "auto retry rejected or unknown task=%s node=%s version=%s", taskflow_id, node_id, version
                    )
                    if is_v2 and failure.exists():
                        _notify_retry_failure(root_pipeline_id, node_id, version, "rejected_or_unknown")
                return

    if is_v2 and wait_times < settings.REQUEST_RETRY_NUMBER:
        try:
            auto_retry_node.apply_async(
                kwargs=dict(
                    taskflow_id=taskflow_id,
                    root_pipeline_id=root_pipeline_id,
                    node_id=node_id,
                    retry_times=retry_times,
                    engine_ver=engine_ver,
                ),
                headers={
                    "sops_auto_retry": {
                        "version": version,
                        "archived_time": archived_time,
                        "wait_times": wait_times + 1,
                    }
                },
                queue=VERSIONED_RETRY_QUEUE,
                routing_key=VERSIONED_RETRY_QUEUE,
                countdown=2 ** min(wait_times, 4),
            )
            return
        except Exception:
            logger.exception("auto retry enqueue failed node=%s version=%s", node_id, version)
    logger.error("auto retry wait exhausted task=%s node=%s version=%s", taskflow_id, node_id, version)
    if is_v2 and failure.exists():
        _notify_retry_failure(root_pipeline_id, node_id, version, "wait_exhausted")


@current_app.task(acks_late=True)
def dispatch_timeout_nodes(record_id: int):
    record = TimeoutNodesRecord.objects.get(id=record_id)
    nodes = json.loads(record.timeout_nodes)
    metrics.TASKFLOW_TIMEOUT_NODES_NUMBER.labels(hostname=HOST_NAME).set(len(nodes))
    error = None
    for node in nodes:
        node_id, _, version = node.rpartition("_") if isinstance(node, str) else ("", "", "")
        if not node_id or not version:
            logger.error("invalid timeout node in record=%s", record_id)
            continue
        try:
            execute_node_timeout_strategy.apply_async(
                kwargs={"node_id": node_id, "version": version},
                queue="timeout_node_execute",
                routing_key="timeout_node_execute",
            )
        except Exception as exc:
            logger.exception("timeout dispatch failed record=%s node=%s version=%s", record_id, node_id, version)
            error = exc
    if error is not None:
        raise error


@current_app.task(ignore_result=True)
@metrics.setup_histogram(metrics.TASKFLOW_TIMEOUT_NODES_PROCESSING_TIME)
def execute_node_timeout_strategy(node_id, version):
    timeout_config = (
        TimeoutNodeConfig.objects.filter(node_id=node_id).only("task_id", "root_pipeline_id", "action").first()
    )
    if not timeout_config:
        logger.warning("timeout config removed node=%s version=%s", node_id, version)
        return {"result": False, "message": _("超时配置已移除"), "data": None}
    task_id, action, root_pipeline_id = (
        timeout_config.task_id,
        timeout_config.action,
        timeout_config.root_pipeline_id,
    )
    task_inst = TaskFlowInstance.objects.get(pk=task_id)

    # 判断当前节点是否符合策略执行要求
    is_process_current_node = Process.objects.filter(
        root_pipeline_id=root_pipeline_id, current_node_id=node_id
    ).exists()
    node_match = State.objects.filter(
        node_id=node_id, root_id=root_pipeline_id, version=version, name=bamboo_engine_states.RUNNING
    ).exists()
    if not (node_match and is_process_current_node):
        message = _(
            f"超时策略激活失败: 节点[ID: {node_id}], 版本[{version}], 任务[ID: {task_id}] 现已通过 | execute_node_timeout_strategy"
        )
        logger.error(message)
        return {"result": False, "message": message, "data": None}

    handler = node_timeout_handler[action]
    action_result = handler.deal_with_timeout_node(task_inst, node_id)
    logger.info(
        f"[execute_node_timeout_strategy] node {node_id} with version {version} in task {task_id} "
        f"action result is: {action_result}."
    )

    return action_result


def enqueue_child_callback(child_task_id, event_id, retry_times=0, **options):
    # 旧 worker 按 task_id 读写整列 extra_info，不能让它命中带事件的记录。
    # 未被新版领取的事件仍为 pending，后续扫描会再次投递。
    task_callback.apply_async(
        kwargs={"task_id": None, "child_task_id": child_task_id, "event_id": event_id, "retry_times": retry_times},
        queue=CHILD_EVENT_QUEUE,
        routing_key=CHILD_EVENT_QUEUE,
        **options,
    )


@current_app.task
def task_callback(task_id, retry_times=0, *args, child_task_id=None, **kwargs):
    if child_task_id is not None:
        if task_id is not None or not kwargs.get("event_id"):
            logger.error("invalid child callback task=%s child=%s", task_id, child_task_id)
            return False
        task_id = child_task_id
    try:
        tcb = TaskCallBacker(task_id, *args, **kwargs)
    except Exception:
        logger.exception("unable to load callback task=%s", task_id)
        return False
    if not tcb.check_record_existence():
        message = f"[task_callback] task_id {task_id} does not in TaskCallBackRecord."
        logger.error(message)
        return
    if tcb.record.url and (child_task_id is not None or kwargs.get("event_id")):
        logger.error("child callback resolved to URL record task=%s", task_id)
        return False
    if not tcb.record.url:
        tcb.attempt = retry_times
        try:
            result = tcb.callback()
        except Exception:
            logger.exception("child callback failed task=%s event=%s", task_id, tcb.event_id)
            return False
        if tcb.recheck_delay:
            enqueue_child_callback(task_id, tcb.event_id, retry_times, countdown=tcb.recheck_delay)
        elif tcb.retryable:
            if retry_times >= settings.REQUEST_RETRY_NUMBER:
                tcb.exhaust()
            else:
                enqueue_child_callback(task_id, tcb.event_id, retry_times + 1, countdown=1)
        return result

    try:
        result = tcb.callback()
    except Exception as e:
        logger.exception(f"[task_callback] task_id {task_id}, retry_times {retry_times} callback error: {e}")
        result = False

    if result is None:
        return

    if not result and retry_times < settings.REQUEST_RETRY_NUMBER:
        task_callback.apply_async(
            kwargs=dict(task_id=task_id, retry_times=retry_times + 1, **kwargs),
            queue="task_callback",
            routing_key="task_callback",
            countdown=1,
        )
        return
    tcb.update_record(
        extra_info=json.dumps({**tcb.extra_info, **kwargs}),
        status=CallbackStatus.SUCCESS.value if result else CallbackStatus.FAIL.value,
        callback_time=timezone.now(),
    )


@current_app.task
def review_child_callbacks():
    # 按关系主键轮转，跳过正常等待中的节点。每批只查有限数量的子任务。
    cursor_key = "taskflow:child_callback_cursor"
    # 固定本轮上界。即使每分钟新增超过一批关系，旧的待交付事件也能轮到下一次复核。
    cursor, upper = cache.get(cursor_key) or (
        0,
        TaskFlowRelation.objects.order_by("-pk").values_list("pk", flat=True).first(),
    )
    if not upper:
        return
    ids = list(
        TaskFlowRelation.objects.filter(pk__gt=cursor, pk__lte=upper).order_by("pk").values_list("pk", "task_id")[:100]
    )
    tasks = TaskFlowInstance.objects.filter(pk__in=[task_id for _, task_id in ids], is_child_taskflow=True)
    roots = dict(tasks.values_list("pk", "pipeline_instance__instance_id"))
    terminal = dict(
        State.objects.filter(
            node_id__in=roots.values(), name__in=[bamboo_engine_states.FINISHED, bamboo_engine_states.REVOKED]
        ).values_list("node_id", "name")
    )
    # 只有没有剩余重试机会的失败才需要补通知。
    failures = {}
    failed = State.objects.filter(root_id__in=roots.values(), name=bamboo_engine_states.FAILED)
    failed = failed.exclude(
        node_id__in=AutoRetryNodeStrategy.objects.filter(
            root_pipeline_id__in=roots.values(), retry_times__lt=F("max_retry_times")
        ).values("node_id")
    )
    for root, node_id, version in failed.values_list("root_id", "node_id", "version"):
        failures.setdefault(root, []).append((node_id, version))
    for record in TaskCallBackRecord.objects.filter(task_id__in=roots, url=""):
        try:
            root = roots[record.task_id]
            _review_child(record, terminal.get(root), failures.get(root, []))
        except Exception:
            logger.exception("child callback review failed task=%s", record.task_id)
    if ids and ids[-1][0] < upper:
        cache.set(cursor_key, (ids[-1][0], upper), timeout=None)
    else:
        cache.delete(cursor_key)


def _review_child(record, terminal, failures):
    info = json.loads(record.extra_info)
    legacy_event = info.get("events", {}).get(info.get("event_id"), {})
    if (
        info.get("operation")
        or legacy_event.get("state") == "pending"
        or any(event["state"] == "sending" for event in info.get("events", {}).values())
    ):
        with transaction.atomic():
            record = TaskCallBackRecord.objects.select_for_update().get(pk=record.pk)
            info = json.loads(record.extra_info)
            record.expire_child_claims(info)
            legacy_event = info.get("events", {}).get(info.get("event_id"), {})
            if legacy_event.get("state") == "pending":
                legacy_event.update(state="unknown", reason="legacy_worker_outcome_unknown")
                save_callback_info(record, info, CallbackStatus.FAIL)
        if info.get("operation"):
            return
    events = info.get("events", {})
    created = False
    if terminal:
        success = terminal == bamboo_engine_states.FINISHED
        if info.get("task_success") is not success and not any(
            event["kind"] == ("finished" if success else "revoked") for event in events.values()
        ):
            created = register_child_result(record.task_id, success)
    elif info.get("task_success") is not False:
        for node_id, version in failures:
            created = register_child_result(record.task_id, False, node_id, version) or created
    if created:
        record.refresh_from_db(fields=["extra_info"])
        events = json.loads(record.extra_info)["events"]
    for event_id, event in events.items():
        if event["state"] == "pending" and event.get("next_check", 0) <= time.time():
            enqueue_child_callback(record.task_id, event_id, event["attempt"])


def get_callback_failure_state_context(engine_ver, node_id, node_version):
    context = {
        "outcome": "actionable_callback_failure",
        "reason": "state_unavailable",
        "current_node_version": None,
        "current_node_state": None,
        "current_node_skip": None,
    }
    if engine_ver != EngineConfig.ENGINE_VER_V2:
        return context

    try:
        current_state = BambooDjangoRuntime().get_state_or_none(node_id)
    except Exception:
        context["reason"] = "state_lookup_failed"
        return context

    if current_state is None:
        context["reason"] = "state_not_found"
        return context

    context.update(
        {
            "current_node_version": current_state.version,
            "current_node_state": current_state.name,
            "current_node_skip": current_state.skip,
        }
    )
    if current_state.version != node_version:
        context.update({"outcome": "stale_callback_ignored", "reason": "node_version_mismatch"})
    elif current_state.name in {
        bamboo_engine_states.FINISHED,
        bamboo_engine_states.REVOKED,
        bamboo_engine_states.FAILED,
    }:
        context.update({"outcome": "stale_callback_ignored", "reason": "node_already_terminal"})
    else:
        context["reason"] = "active_node_retry_exhausted"

    return context


@current_app.task
def async_node_callback_retry(
    engine_ver, node_id, node_version, callback_data, taskflow_id=None, project_id=None, retry_times=0
):
    """
    异步重试 node_callback，用于处理 sleep process 相关错误的情况
    :param engine_ver: 引擎版本
    :param node_id: 节点ID
    :param node_version: 节点版本
    :param callback_data: 回调数据
    :param taskflow_id: 任务流ID（可选）
    :param project_id: 项目ID（可选）
    :param retry_times: 当前重试次数，最多重试3次
    """
    MAX_ASYNC_RETRY_TIMES = 3

    logger.info(
        "[async_node_callback_retry] retry_times: {}, engine_ver: {}, node_id: {}, node_version: {}".format(
            retry_times, engine_ver, node_id, node_version
        )
    )

    dispatcher = NodeCommandDispatcher(engine_ver=engine_ver, node_id=node_id, taskflow_id=taskflow_id)

    with start_trace(
        "async_node_callback_retry", propagate=True, project_id=project_id, call_from=CallFrom.BACKEND.value
    ):
        lookup_failed = False
        if engine_ver == EngineConfig.ENGINE_VER_V2:
            context = get_callback_failure_state_context(engine_ver, node_id, node_version)
            lookup_failed = context["reason"] == "state_lookup_failed"
            if not lookup_failed and (
                context["current_node_version"] != node_version
                or context["current_node_state"] != bamboo_engine_states.RUNNING
            ):
                logger.warning(
                    "[async_node_callback_retry] outcome=%s reason=%s node_id=%s callback_node_version=%s "
                    "current_node_version=%s current_node_state=%s current_node_skip=%s",
                    context["outcome"],
                    context["reason"],
                    node_id,
                    node_version,
                    context["current_node_version"],
                    context["current_node_state"],
                    context["current_node_skip"],
                )
                return {"result": False, "message": context["reason"]}
        if lookup_failed:
            # 还未调用引擎，沿用原消息和重试上限，下一次仍需验证版本。
            error_reason = "state_lookup_failed"
            callback_result = {"result": False, "message": error_reason}
        else:
            callback_result = dispatcher.dispatch(
                command="callback", operator="", version=node_version, data=callback_data
            )
            error_reason = get_callback_error_reason(callback_result)
        logger.info(
            "[async_node_callback_retry] outcome=attempt_result engine_ver={} taskflow_id={} node_id={} "
            "callback_node_version={} retry_times={} success={} error_reason={} error_code={}".format(
                engine_ver,
                taskflow_id,
                node_id,
                node_version,
                retry_times,
                callback_result.get("result"),
                error_reason,
                callback_result.get("code"),
            )
        )

        # 如果成功，直接返回
        if callback_result.get("result"):
            logger.info(
                "[async_node_callback_retry] outcome=success engine_ver={} taskflow_id={} node_id={} "
                "callback_node_version={} retry_times={}".format(
                    engine_ver, taskflow_id, node_id, node_version, retry_times
                )
            )
            return callback_result

        if retry_times < MAX_ASYNC_RETRY_TIMES and (
            lookup_failed
            or callback_retryable(callback_result, engine_ver, node_id, node_version, BambooDjangoRuntime(), dispatcher)
        ):
            logger.warning(
                "[async_node_callback_retry] outcome=retry_scheduled engine_ver={} taskflow_id={} node_id={} "
                "callback_node_version={} retry_times={} error_reason={} error_code={}".format(
                    engine_ver,
                    taskflow_id,
                    node_id,
                    node_version,
                    retry_times,
                    error_reason,
                    callback_result.get("code"),
                )
            )
            async_node_callback_retry.apply_async(
                kwargs={
                    "engine_ver": engine_ver,
                    "node_id": node_id,
                    "node_version": node_version,
                    "callback_data": callback_data,
                    "taskflow_id": taskflow_id,
                    "project_id": project_id,
                    "retry_times": retry_times + 1,
                },
                queue="task_callback",
                routing_key="task_callback",
                countdown=env.ASYNC_NODE_CALLBACK_RETRY_INTERVAL,
            )
        else:
            state_context = get_callback_failure_state_context(engine_ver, node_id, node_version)
            log = logger.warning if state_context["outcome"] == "stale_callback_ignored" else logger.error
            log(
                "[async_node_callback_retry] outcome={} reason={} engine_ver={} taskflow_id={} node_id={} "
                "callback_node_version={} current_node_version={} current_node_state={} current_node_skip={} "
                "retry_times={} error_reason={} error_code={}".format(
                    state_context["outcome"],
                    state_context["reason"],
                    engine_ver,
                    taskflow_id,
                    node_id,
                    node_version,
                    state_context["current_node_version"],
                    state_context["current_node_state"],
                    state_context["current_node_skip"],
                    retry_times,
                    error_reason,
                    callback_result.get("code"),
                )
            )

        return callback_result


@current_app.task
def ai_analysis_notify(
    bk_biz_id: str,
    task_id: str,
    executor: str,
    receivers: str,
    msg_type: str,
    ai_analysis_notify_types: dict,
    username: str,
):
    """
    AI分析通知任务 个人通知
    """
    try:

        # ai_analysis_notify_types 格式为 {"success": ["rtx","email"...], "fail": ["rtx","email"...]}
        # receivers: executor,user1,user2,user3
        logger.info(
            f"[ai_analysis_notify] start processing, bk_biz_id: {bk_biz_id}, task_id: {task_id}, msg_type: {msg_type}"
        )

        task_summary, task_error_analysis = get_ai_analysis_report(bk_biz_id, task_id, msg_type, username)

        if msg_type == ATOM_FAILED and task_error_analysis and task_summary:

            notify_type = ai_analysis_notify_types.get("fail", [])

            # 发送任务总结报告
            title = env.AI_SUMMARY_TASK_NOTIFY_TITLE
            CmsiSender().send(
                executor=executor, receivers=receivers, notify_type=notify_type, title=title, content=task_summary
            )
            logger.info(
                f"[ai_analysis_notify] failed task summary sent, task_id: {task_id}, "
                f"notify_type: {notify_type}, msg_type: {msg_type}"
            )

            # 发送错误分析
            title = env.AI_ANALYSIS_FAIL_TASK_NOTIFY_TITLE
            CmsiSender().send(
                executor=executor,
                receivers=receivers,
                notify_type=notify_type,
                title=title,
                content=task_error_analysis,
            )
            logger.info(
                f"[ai_analysis_notify] failed task error analysis sent, task_id: {task_id}, "
                f"notify_type: {notify_type}, msg_type: {msg_type}"
            )

        elif msg_type == TASK_FINISHED and task_summary:

            notify_type = ai_analysis_notify_types.get("success", [])

            # 发送任务执行情况总结
            title = env.AI_SUMMARY_TASK_NOTIFY_TITLE
            CmsiSender().send(
                executor=executor, receivers=receivers, notify_type=notify_type, title=title, content=task_summary
            )
            logger.info(
                f"[ai_analysis_notify] finished task success summary sent, task_id: {task_id}, "
                f"notify_type: {notify_type}, msg_type: {msg_type}"
            )

    except Exception as e:
        logger.exception(f"[ai_analysis_notify] error occurred, task_id: {task_id}, msg_type: {msg_type}, error: {e}")


@current_app.task
def ai_analysis_notify_group_chat(bk_biz_id: str, task_id: str, ai_notify_group: dict, msg_type: str, username: str):
    """
    AI分析通知任务 群聊通知
    """

    try:

        logger.info(
            f"[ai_analysis_notify_group_chat] start processing, bk_biz_id: {bk_biz_id}, "
            f"task_id: {task_id}, msg_type: {msg_type}"
        )

        chat_id, url, mentioned_str = get_ai_analysis_notify_group_config(ai_notify_group, msg_type)
        if not chat_id or not url or not mentioned_str:
            logger.error(
                f"[ai_analysis_notify_group_chat] incomplete group config, task_id: {task_id}, msg_type: {msg_type}"
            )
            return

        task_summary, task_error_analysis = get_ai_analysis_report(bk_biz_id, task_id, msg_type, username)

        # 消息发送
        if msg_type == ATOM_FAILED:
            # 发送任务总结报告
            content = "{}".format(str(task_summary))
            ai_wechat_group_notify_request(url, chat_id, content, "markdown_v2", msg_type, task_id)
            logger.info(
                f"[ai_analysis_notify_group_chat] failed task summary sent, "
                f"task_id: {task_id}, msg_type: {msg_type}"
            )

            # 发送错误分析
            content = "{}".format(str(task_error_analysis))
            ai_wechat_group_notify_request(url, chat_id, content, "markdown_v2", msg_type, task_id)
            logger.info(
                f"[ai_analysis_notify_group_chat] failed task error analysis sent, task_id: {task_id}, "
                f"msg_type: {msg_type}"
            )

        elif msg_type == TASK_FINISHED:
            # 发送任务总结报告
            content = "{}".format(str(task_summary))
            ai_wechat_group_notify_request(url, chat_id, content, "markdown_v2", msg_type, task_id)
            logger.info(
                f"[ai_analysis_notify_group_chat] finished task success summary sent, task_id: {task_id},"
                f" msg_type: {msg_type}"
            )

        # 发送被@的成员
        ai_wechat_group_notify_request(url, chat_id, mentioned_str, "markdown", msg_type, task_id)
        logger.info(
            f"[ai_analysis_notify_group_chat] mentioned members sent, task_id: {task_id}, " f"msg_type: {msg_type}"
        )

    except Exception as e:
        logger.exception(
            f"[ai_analysis_notify_group_chat] error occurred, task_id: {task_id}, msg_type: {msg_type}, error: {e}"
        )


def get_ai_analysis_report(bk_biz_id: str, task_id: str, msg_type: str, username: str) -> tuple:
    """
    AI分析报告
    """

    task_summary = None
    task_error_analysis = None
    bk_sops_agent_client = BKSopsAgentClient(env.AI_SOPS_AGENT_URL, AgentRequestType.USER, username)

    if msg_type == ATOM_FAILED:
        task_summary = bk_sops_agent_client.summarize_task_execution(bk_biz_id, task_id)
        task_error_analysis = bk_sops_agent_client.analyze_task_error(bk_biz_id, task_id)

        if not task_summary:
            logger.error(
                f"[get_ai_analysis_report] summarize task execution failed, "
                f"bk_biz_id: {bk_biz_id}, task_id: {task_id}, msg_type: {msg_type}"
            )

        if not task_error_analysis:
            logger.error(
                f"[get_ai_analysis_report] analyze task error failed, "
                f"bk_biz_id: {bk_biz_id}, task_id: {task_id}, msg_type: {msg_type}"
            )

    elif msg_type == TASK_FINISHED:
        task_summary = bk_sops_agent_client.summarize_task_execution(bk_biz_id, task_id)

        if not task_summary:
            logger.error(
                f"[get_ai_analysis_report] summarize task execution failed, "
                f"bk_biz_id: {bk_biz_id}, task_id: {task_id}, msg_type: {msg_type}"
            )

    return task_summary, truncate_error_analysis_content(task_error_analysis)


def truncate_error_analysis_content(content, max_bytes=4000) -> str:
    """
    优先缩减JOB执行日志和脚本内容, 保留错误分析和解决步骤。
    max_bytes 为 UTF-8 编码后的字节上限。
    """

    def _byte_len(s):
        return len(s.encode("utf-8"))

    if not content or _byte_len(content) <= max_bytes:
        return content

    logger.info(
        f"[truncate_error_analysis_content] start truncate content length: "
        f"{_byte_len(content)}, max_bytes: {max_bytes}"
    )

    truncate_hint = "\n> （内容过长已省略，请前往JOB平台查看完整日志）\n"
    collapsible_patterns = [
        re.compile(r"(脚本内容[^\n]*\n[^\n]*```[^\n]*\n)([\s\S]*?)(\n[^\n]*```)"),
        re.compile(r"(JOB执行日志[^\n]*\n[^\n]*```[^\n]*\n)([\s\S]*?)(\n[^\n]*```)"),
    ]

    result = content
    for pattern in collapsible_patterns:
        if _byte_len(result) <= max_bytes:
            break
        match = pattern.search(result)
        if match:
            result = result[: match.start(2)] + truncate_hint + result[match.end(2) :]

    if _byte_len(result) <= max_bytes:
        return result

    suffix = "\n\n...(content truncated)"
    suffix_bytes = _byte_len(suffix)
    encoded = result.encode("utf-8")[: max_bytes - suffix_bytes]
    return encoded.decode("utf-8", errors="ignore") + suffix


def get_ai_analysis_notify_group_config(ai_analysis_notify_group: dict, msg_type: str) -> tuple:
    """
    AI分析报告群聊通知配置
    """
    try:
        chat_id = None
        url = None
        mentioned_str = None

        if msg_type == ATOM_FAILED:
            group_notify_config = ai_analysis_notify_group.get("fail", {})

        elif msg_type == TASK_FINISHED:
            group_notify_config = ai_analysis_notify_group.get("success", {})

        else:
            return None, None, None

        chat_id = crypto.decrypt(group_notify_config.get("chat_id"))
        url = group_notify_config.get("web_hook")
        valid_url, _allowed_domains = OutboundCallbackValidator.validate_ai_notify_webhook(url)
        if not valid_url:
            logger.error("[get_ai_analysis_notify_group_config] webhook host is not allowed")
            return None, None, None
        mentioned_str = " ".join(
            ["<@{}>".format(mentioned) for mentioned in group_notify_config.get("mentioned_member_list", [])]
        )

    except Exception as e:
        logger.exception(f"[get_ai_analysis_notify_group_config] parse config failed, msg_type: {msg_type}, error: {e}")
        return None, None, None

    return chat_id, url, mentioned_str


def ai_wechat_group_notify_request(
    url: str, chat_id: str, content: str, sent_wehchat_msg_type: str, msg_type: str, task_id: str
):
    """
    发送AI分析群聊通知请求
    """
    try:
        resp = safe_outbound_request(
            method="POST",
            url=url,
            validator=OutboundCallbackValidator.validate_ai_notify_webhook,
            max_redirects=0,
            json={
                "chatid": chat_id,
                "msgtype": sent_wehchat_msg_type,
                sent_wehchat_msg_type: {"content": content},
                "at_short_name": True,
            },
            timeout=5,
        )
        if not (200 <= resp.status_code < 300):
            logger.error(
                f"[ai_analysis_notify_group_chat] send message failed, task_id: {task_id}, "
                f"msg_type: {msg_type}, status: {resp.status_code}, response: {resp.content}"
            )
    except OutboundRequestValidationError:
        logger.error(
            f"[ai_analysis_notify_group_chat] webhook host is not allowed, task_id: {task_id}, msg_type: {msg_type}"
        )
    except Exception as e:
        logger.exception(
            f"[ai_analysis_notify_group_chat] send message failed,  "
            f"task_id: {task_id}, msg_type: {msg_type}, error: {e}"
        )
