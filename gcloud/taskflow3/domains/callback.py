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
from time import time

from bamboo_engine import states
from django.conf import settings
from django.core.exceptions import MultipleObjectsReturned
from django.db import InterfaceError, OperationalError, transaction
from django.db.models import F
from django.utils import timezone
from pipeline.eri.models import ExecutionData, Process, Schedule, State
from pipeline.eri.runtime import BambooDjangoRuntime

from gcloud.constants import CallbackStatus
from gcloud.taskflow3.domains.dispatchers import NodeCommandDispatcher
from gcloud.taskflow3.models import (
    AutoRetryNodeStrategy,
    EngineConfig,
    TaskCallBackRecord,
    TaskFlowInstance,
    TaskFlowRelation,
)
from gcloud.utils.redis_lock import redis_lock
from gcloud.utils.validate import OutboundCallbackValidator, OutboundRequestValidationError, safe_outbound_request

logger = logging.getLogger("root")


def is_sleep_process_error(callback_result):
    """
    检查 callback_result 的 message 中是否包含 sleep process 相关的错误信息
    :param callback_result: 回调结果字典
    :return: bool
    """
    message = callback_result.get("message", "")
    if not message:
        return False
    message_lower = message.lower()
    # 检查是否包含 "can not find sleep process with current node id" 类似的子串
    return "can not find sleep process" in message_lower and "current node" in message_lower


def is_schedule_not_found_error(callback_result):
    """
    检查 callback_result 的 message 中是否包含 Schedule 不存在的错误信息
    :param callback_result: 回调结果字典
    :return: bool
    """
    message = callback_result.get("message", "")
    if not message:
        return False
    message_lower = message.lower()
    # 检查是否包含 "Schedule matching query does not exist" 或 "schedule" 和 "does not exist" 类似的子串
    return "schedule matching query does not exist" in message_lower or (
        "schedule" in message_lower and "does not exist" in message_lower
    )


def get_callback_error_reason(callback_result):
    message = (callback_result.get("message") or "").lower()
    if is_sleep_process_error(callback_result):
        return "sleep_process_missing"
    if is_schedule_not_found_error(callback_result):
        return "schedule_not_found"
    if "schedule is already expired" in message:
        return "schedule_expired"
    if "node version" in message and "not exist" in message:
        return "node_version_not_exist"
    return "unknown"


def callback_retryable(result, engine_ver, node_id, version, runtime, dispatcher):
    if result.get("result"):
        return False
    retryable = getattr(dispatcher, "callback_retryable", None)
    if not isinstance(retryable, bool):
        retryable = is_sleep_process_error(result) or is_schedule_not_found_error(result)
    if not retryable or engine_ver == EngineConfig.ENGINE_VER_V1:
        return retryable
    try:
        state = runtime.get_state_or_none(node_id)
    except Exception as exc:
        # 此次尚未交付，数据库暂时不可用时下一次仍需重新校验节点版本。
        logger.exception("callback state lookup failed node=%s version=%s", node_id, version)
        return isinstance(exc, (OperationalError, InterfaceError))
    return bool(state and state.version == version and state.name == states.RUNNING)


def save_callback_info(record, info, status):
    record.extra_info = json.dumps(info)
    record.status = status.value
    record.callback_time = timezone.now()
    record.save(update_fields=["extra_info", "status", "callback_time"])


@transaction.atomic
def register_child_result(task_id, task_success, node_id=None, version=None, retry_reason=None):
    record = TaskCallBackRecord.objects.select_for_update().get(task_id=task_id, url="")
    info = json.loads(record.extra_info)
    if task_success and info.get("task_success") is True and record.status == CallbackStatus.SUCCESS.value:
        return None
    kind = "finished" if task_success else "revoked"
    if node_id:
        kind = "failed"
    event_id = f"{kind}:{node_id or task_id}:{version or ''}"
    if node_id:
        failure = State.objects.filter(node_id=node_id, version=version, name=states.FAILED).first()
        if not failure:
            return None
        event_id += f":{failure.archived_time}"
    events = info.setdefault("events", {})
    if event_id in events:
        return None
    events[event_id] = {
        "node_id": node_id,
        "version": version,
        "kind": kind,
        "state": "pending",
        "attempt": 0,
        "archived_time": str(failure.archived_time) if node_id else None,
        "retry_reason": retry_reason,
    }
    save_callback_info(record, info, CallbackStatus.READY)
    return event_id


def accept_child_event(record, info, event_id):
    event = info["events"][event_id]
    event.update(state="accepted", reason="")
    info.update(task_id=record.task_id, task_success=event["kind"] == "finished")
    if event["kind"] == "failed":
        info["failure_event"] = event_id
    save_callback_info(record, info, CallbackStatus.SUCCESS)


class TaskCallBacker:
    def __init__(self, task_id, *args, **kwargs):
        self.task_id = task_id
        records = TaskCallBackRecord.objects.filter(task_id=self.task_id)
        self.record = records.first()
        if self.record and not self.record.url and records.exclude(pk=self.record.pk).exists():
            raise MultipleObjectsReturned(f"conflicting child callback records task={task_id}")
        self.record_extra_info = json.loads(self.record.extra_info) if self.record else {}
        self.event_id = kwargs.get("event_id")
        self.retryable = False
        self.recheck_delay = None
        self.attempt = 0
        self.dispatch_started = False
        self.extra_info = {"task_id": self.task_id, **self.record_extra_info, **kwargs}

    def check_record_existence(self):
        return True if self.record else False

    def update_record(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self.record, key, value)
        self.record.save(update_fields=list(kwargs.keys()))

    def callback(self):
        """
        :return: 返回True代表回调成功，False代表回调失败，None代表忽略本次回调
        """
        if self.record.url:
            return self._url_callback()
        return self._subprocess_callback()

    @transaction.atomic
    def _transition(self, expected, target, reason=""):
        record = TaskCallBackRecord.objects.select_for_update().get(pk=self.record.pk)
        info = json.loads(record.extra_info)
        event = info["events"][self.event_id]
        if event["state"] != expected:
            return False
        if target == "exhausted":
            event["last_error"] = event.get("reason")
        if target == "sending" or reason == "lock_busy":
            # 旧 worker 会把 kwargs 写回顶层，即使派发失败也可能报告成功。不能再次派发。
            if info.get("event_id") == self.event_id:
                event.update(state="unknown", reason="legacy_worker_outcome_unknown")
                save_callback_info(record, info, CallbackStatus.FAIL)
                return False
            if event["attempt"] > self.attempt or event.get("next_check", 0) > time():
                return False
            if info.get("operation") or any(e["state"] == "sending" for e in info["events"].values()):
                return False
            if event["attempt"] > settings.REQUEST_RETRY_NUMBER:
                event.update(state="exhausted", reason="retry_limit", last_error=event.get("reason"))
                save_callback_info(record, info, CallbackStatus.FAIL)
                return False
            event.pop("next_check", None)
            event["attempt"] += 1
            event["started"] = time()
        if target == "accepted":
            accept_child_event(record, info, self.event_id)
            return True
        if reason in ("prior_failure_in_flight", "parent_suspended", "parent_registering"):
            event["attempt"] -= 1
        if reason in ("parent_suspended", "parent_registering"):
            # 按事件定向复查，重复消息和全表轮转扫描共用同一个到期时间。
            self.recheck_delay = 30 if reason == "parent_suspended" else 5
            event["next_check"] = time() + self.recheck_delay
        event.update(state=target, reason=reason)
        status = CallbackStatus.FAIL
        if target in ("pending", "sending"):
            status = CallbackStatus.READY
        elif target == "stale":
            status = CallbackStatus.SUCCESS if "task_success" in info else CallbackStatus.READY
        save_callback_info(record, info, status)
        self.record_extra_info = info
        return True

    def _legacy_event(self):
        # 老消息只带 task_success，记录中的 node_id 属于父节点。按子实例重建来源。
        info = self.record_extra_info
        if self.extra_info["task_success"]:
            return register_child_result(self.task_id, True)
        root = TaskFlowInstance.objects.get(pk=self.task_id).pipeline_instance.instance_id
        state = State.objects.filter(node_id=root).first()
        if not state or state.name == states.FINISHED or info.get("task_success") is True:
            return None
        if state.name == states.REVOKED:
            return register_child_result(self.task_id, False)
        failed = list(State.objects.filter(root_id=root, name=states.FAILED)[:2])
        if len(failed) != 1:
            logger.warning("legacy child failure has no unique source task=%s", self.task_id)
            return None
        failure = failed[0]
        if AutoRetryNodeStrategy.objects.filter(
            node_id=failure.node_id, root_pipeline_id=root, retry_times__lt=F("max_retry_times")
        ).exists():
            logger.warning("legacy child failure may still retry task=%s", self.task_id)
            return None
        return register_child_result(self.task_id, False, failure.node_id, failure.version)

    def _subprocess_callback(self):
        info = self.record_extra_info
        if not self.event_id:
            self.event_id = self._legacy_event()
            if not self.event_id:
                return None

        node_id, version = info["node_id"], info["node_version"]
        with redis_lock(settings.redis_inst, key=f"sc_{node_id}_{version}") as (acquired, err):
            if not acquired:
                logger.warning("child callback lock busy task=%s event=%s error=%s", self.task_id, self.event_id, err)
                self.retryable = self._transition("pending", "pending", "lock_busy")
                return False
            if not self._transition("pending", "sending", "dispatch_outcome_unknown"):
                return None
            try:
                return self._deliver(node_id, version)
            except Exception as exc:
                if isinstance(exc, OperationalError) and not self.dispatch_started:
                    logger.exception("child callback lookup failed task=%s event=%s", self.task_id, self.event_id)
                    self.retryable = self._transition("sending", "pending", "lookup_failed")
                    return False
                self._transition("sending", "unknown", "dispatch_exception")
                logger.exception("child callback requires review task=%s event=%s", self.task_id, self.event_id)
                return False

    def _deliver(self, node_id, version):
        info = self.record_extra_info
        event = info["events"][self.event_id]
        relation = TaskFlowRelation.objects.get(task_id=self.task_id)
        child = TaskFlowInstance.objects.get(pk=self.task_id)
        root = child.pipeline_instance.instance_id
        runtime = BambooDjangoRuntime()
        parent = runtime.get_state_or_none(node_id)
        success = event["kind"] == "finished"
        if (
            not parent
            or parent.version != version
            or parent.name not in (states.RUNNING, states.FAILED, states.SUSPENDED)
        ):
            self._transition("sending", "stale", "parent_changed")
            return False
        if not TaskFlowInstance.objects.filter(
            pk=relation.parent_task_id, pipeline_instance__instance_id=parent.root_id
        ).exists():
            self._transition("sending", "unknown", "parent_relation_mismatch")
            return False
        if State.objects.filter(node_id=parent.root_id, name__in=[states.REVOKED, states.FINISHED]).exists():
            self._transition("sending", "stale", "parent_terminal")
            return False
        if parent.name == states.SUSPENDED:
            # 存量已启动的预约暂停仍在等本轮结果，继续后接续。
            if parent.started_time is not None:
                self._transition("sending", "pending", "parent_suspended")
            else:
                self._transition("sending", "stale", "parent_not_started")
            return False
        if event["node_id"]:
            failure = State.objects.filter(
                root_id=root, node_id=event["node_id"], version=event["version"], name=states.FAILED
            ).first()
            if not failure or str(failure.archived_time) != event["archived_time"]:
                self._transition("sending", "stale", "child_recovered")
                return False
        if event["kind"] == "revoked" and not State.objects.filter(node_id=root, name=states.REVOKED).exists():
            self._transition("sending", "stale", "child_not_revoked")
            return False
        if not success and State.objects.filter(node_id=root, name=states.FINISHED).exists():
            self._transition("sending", "stale", "child_finished")
            return False
        if success:
            if (
                not State.objects.filter(node_id=root, name=states.FINISHED).exists()
                or not ExecutionData.objects.filter(node_id=root).exists()
            ):
                self.retryable = True
                self._transition("sending", "pending", "child_outputs_not_ready")
                return False
            runtime.get_execution_data_outputs(root)
        if parent.name == states.RUNNING and info.get("failure_event"):
            # 上次失败还在引擎队列里，等待扫描复核，不耗尽后续成功事件的投递次数。
            self._transition("sending", "pending", "prior_failure_in_flight")
            return False
        if parent.name == states.FAILED:
            if not success:
                self._transition("sending", "stale", "parent_already_failed")
                return False
            if not child.change_parent_task_node_state_to_running():
                # 失败调度可能仍在释放锁。尚未调用引擎，可按原重试预算复核。
                self.retryable = self._transition("sending", "pending", "parent_recovery_blocked")
                return False
        # 快速子流程可能早于父插件返回。最后一次尝试仍在注册调度时，延后复核。
        if (
            self.attempt >= settings.REQUEST_RETRY_NUMBER
            and not Schedule.objects.filter(node_id=node_id, version=version).exists()
            and Process.objects.filter(
                root_pipeline_id=parent.root_id, current_node_id=node_id, dead=False, frozen=False
            ).exists()
        ):
            self._transition("sending", "pending", "parent_registering")
            return False
        payload = {k: info[k] for k in ("source", "node_id", "node_version", "engine_ver") if k in info}
        payload.update(task_id=self.task_id, task_success=success, event_id=self.event_id)
        dispatcher = NodeCommandDispatcher(
            engine_ver=info["engine_ver"], node_id=node_id, taskflow_id=relation.parent_task_id
        )
        self.dispatch_started = True
        result = dispatcher.dispatch(command="callback", operator="", version=version, data=payload, child_event=True)
        if result.get("result"):
            self._transition("sending", "accepted")
            return True
        self.retryable = callback_retryable(result, info["engine_ver"], node_id, version, runtime, dispatcher)
        self._transition("sending", "pending" if self.retryable else "unknown", get_callback_error_reason(result))
        return False

    def exhaust(self):
        self._transition("pending", "exhausted", "retry_limit")
        logger.error("child callback exhausted task=%s event=%s", self.task_id, self.event_id)

    def _url_callback(self):
        with redis_lock(settings.redis_inst, key=f"url_callback_lock_{self.task_id}") as (acquired_result, err):
            if not acquired_result:
                # 如果对应节点已经在回调，则直接忽略本次回调
                logger.error(f"[TaskCallBacker _url_callback] get lock error: {err}")
                return None
            url = self.record.url
            callback_version = self.record_extra_info.get("callback_version")
            payload_kwargs = (
                {"json": self.extra_info}
                if callback_version == TaskCallBackRecord.CALLBACK_VERSION_V2
                else {"data": self.extra_info}
            )
            try:
                # Let DNS failures propagate to the existing Celery retry path.
                response = safe_outbound_request(
                    method="POST",
                    url=url,
                    validator=lambda target_url: OutboundCallbackValidator.validate(
                        target_url, raise_on_dns_error=True
                    ),
                    max_redirects=0,
                    timeout=10,
                    **payload_kwargs,
                )
            except OutboundRequestValidationError:
                # 白名单拦截是确定结果，重试不会成功：直接记为失败并写明原因，返回 None 停止重试
                logger.error("[TaskCallBacker _url_callback] task_id=%s host is not allowed", self.task_id)
                self.update_record(
                    extra_info=json.dumps(
                        {**self.record_extra_info, "callback_error": "callback_url host is not allowed"}
                    ),
                    status=CallbackStatus.FAIL.value,
                    callback_time=timezone.now(),
                )
                return None
            if 200 <= response.status_code < 300:
                return True
            logger.warning("Task callback failed: task_id=%s status_code=%s", self.task_id, response.status_code)
            return False
