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

import datetime
import json
import logging

from bamboo_engine import states as bamboo_engine_states
from bk_monitor_report.reporter import MonitorReporter
from django.conf import settings
from django.db import transaction
from django.dispatch import receiver
from pipeline.core.pipeline import Pipeline
from pipeline.engine.signals import activity_failed, pipeline_end, pipeline_revoke
from pipeline.eri.models import State
from pipeline.eri.signals import (
    execute_interrupt,
    post_set_state,
    pre_service_execute,
    pre_service_schedule,
    schedule_interrupt,
)
from pipeline.models import PipelineInstance
from pipeline.signals import post_pipeline_finish, post_pipeline_revoke
from webhook.signals import event_broadcast_signal

import env
from gcloud.constants import TaskCreateMethod, WebhookEventType, WebhookScopeType
from gcloud.core.task_tenant import resolve_task_tenant
from gcloud.shortcuts.message import ATOM_FAILED, TASK_FINISHED
from gcloud.taskflow3.celery.settings import VERSIONED_RETRY_QUEUE
from gcloud.taskflow3.celery.tasks import (
    ai_analysis_notify,
    ai_analysis_notify_group_chat,
    auto_retry_node,
    enqueue_child_callback,
    send_taskflow_message,
    task_callback,
)
from gcloud.taskflow3.domains.callback import register_child_result
from gcloud.taskflow3.domains.dispatchers import TaskCommandDispatcher
from gcloud.taskflow3.domains.node_timeout_strategy import timeout_skip
from gcloud.taskflow3.models import (
    AutoRetryNodeStrategy,
    EngineConfig,
    TaskCallBackRecord,
    TaskFlowInstance,
    TimeoutNodeConfig,
)
from gcloud.taskflow3.signals import taskflow_finished, taskflow_revoked
from gcloud.taskflow3.utils import add_node_name_to_status_tree
from gcloud.utils.json import safe_for_json

logger = logging.getLogger("celery")


def _finish_taskflow_and_send_signal(instance_id, sig, task_success=False):
    task = TaskFlowInstance.objects.filter(pipeline_instance__instance_id=instance_id).first()
    if not task:
        logger.error("pipeline archive handler get taskflow error, pipeline_instance_id={}".format(instance_id))
        return

    TaskFlowInstance.objects.filter(id=task.id).update(current_flow="finished")
    sig.send(TaskFlowInstance, task_id=task.id)

    if task_success:
        _check_and_callback(task, task_success=task_success)
        try:
            send_taskflow_message.delay(task_id=task.id, msg_type=TASK_FINISHED)
        except Exception as e:
            logger.exception("send_taskflow_message[taskflow_id=%s] task delay error: %s" % (task.id, e))

    if sig is taskflow_revoked:
        _check_and_callback(task, task_success=False)


def _send_node_fail_message(node_id, pipeline_id, version=None, retry_reason=None):
    try:
        taskflow = TaskFlowInstance.objects.get(pipeline_instance__instance_id=pipeline_id)
    except TaskFlowInstance.DoesNotExist:
        logger.error("pipeline finished handler get taskflow error, pipeline_instance_id=%s" % pipeline_id)
        return
    _check_and_callback(taskflow, task_success=False, node_id=node_id, version=version, retry_reason=retry_reason)

    if taskflow.is_child_taskflow is False:
        try:
            activity = taskflow.get_act_web_info(node_id)
            node_name = activity["name"] if activity else node_id
            send_taskflow_message.delay(task_id=taskflow.id, msg_type=ATOM_FAILED, node_name=node_name)
        except Exception as e:
            logger.exception("pipeline_fail_handler[taskflow_id=%s] task delay error: %s" % (taskflow.id, e))


def send_task_message(pipeline_id, node_id, msg_type):
    try:
        taskflow = TaskFlowInstance.objects.get(pipeline_instance__instance_id=pipeline_id)

        bk_biz_id = taskflow.project.bk_biz_id
        task_id = taskflow.id
        executor = taskflow.pipeline_instance.executor
        # TODO 暂时先使用执行人作为接收人，后续支持通知分组
        receivers = executor
        # 未配置智能体或关闭AI分析通知时不读取模板上的AI通知配置，避免影响后续的webhook事件广播
        # 排除周期任务(周期任务频繁执行，避免频繁调用AI接口产生过多通知)
        need_ai_notify = (
            env.ENABLE_AI_NOTIFICATION
            and (env.AI_SOPS_AGENT_URL or "").strip().rstrip("/")
            and taskflow.create_method != TaskCreateMethod.PERIODIC.value
        )
        ai_notify_type = taskflow.get_ai_notify_type() if need_ai_notify else None
        ai_notify_group = taskflow.get_ai_notify_group() if need_ai_notify else None

        # 提交个人通知任务
        if need_ai_notify and ai_notify_type:

            logger.info(
                f"[send_task_message] ai_analysis_notify apply_async bk_biz_id: {bk_biz_id}, task_id: {task_id}"
            )

            ai_analysis_notify.apply_async(
                kwargs={
                    "bk_biz_id": bk_biz_id,
                    "task_id": task_id,
                    "executor": executor,
                    "receivers": receivers,
                    "msg_type": msg_type,
                    "ai_analysis_notify_types": ai_notify_type,
                    "username": taskflow.recorded_executor_proxy
                    if taskflow.recorded_executor_proxy
                    else taskflow.executor,
                },
                queue="ai_notify",
                routing_key="ai_notify",
            )

        # 提交群聊通知任务
        if need_ai_notify and ai_notify_group:

            logger.info(
                f"[send_task_message] ai_analysis_notify_group_chat apply_async bk_biz_id: "
                f"{bk_biz_id}, task_id: {task_id}"
            )

            ai_analysis_notify_group_chat.apply_async(
                kwargs={
                    "bk_biz_id": bk_biz_id,
                    "task_id": task_id,
                    "ai_notify_group": ai_notify_group,
                    "msg_type": msg_type,
                    "username": taskflow.recorded_executor_proxy
                    if taskflow.recorded_executor_proxy
                    else taskflow.executor,
                },
                queue="ai_notify",
                routing_key="ai_notify",
            )

        resp_data = TaskCommandDispatcher(
            engine_ver=taskflow.engine_ver,
            taskflow_id=taskflow.id,
            pipeline_instance=taskflow.pipeline_instance,
            project_id=taskflow.project_id,
        ).render_current_constants()

        if resp_data["result"]:
            for var in resp_data["data"]:
                if safe_for_json(var["value"]):
                    continue
                var["value"] = str(var["value"].__dict__) if hasattr(var["value"], "__dict__") else str(var["value"])

        scopes = [(WebhookScopeType.TEMPLATE.value, str(taskflow.template_id))]
        extra_info = {
            "delivery_id": taskflow.id,
            "project_id": taskflow.project.id,
            "task_id": taskflow.id,
            "task_name": taskflow.pipeline_instance.name,
            "input_data": resp_data["data"],
            "executor": taskflow.pipeline_instance.executor,
            "start_time": int(taskflow.pipeline_instance.start_time.timestamp()),
            "finish_time": int(taskflow.pipeline_instance.finish_time.timestamp())
            if taskflow.pipeline_instance.finish_time
            else "",
        }
        if msg_type == ATOM_FAILED:
            dispatcher = TaskCommandDispatcher(
                engine_ver=taskflow.engine_ver,
                taskflow_id=taskflow.id,
                pipeline_instance=taskflow.pipeline_instance,
                project_id=taskflow.project.id,
            )
            status_result = dispatcher.get_task_status(with_ex_data=True)
            add_node_name_to_status_tree(
                taskflow.pipeline_instance.execution_data, status_result["data"].get("children", {})
            )
            extra_info.update(
                {
                    "extra_data": {
                        "failed_node": node_id,
                        "failed_node_name": status_result["data"]["children"].get(node_id, {}).get("name"),
                        "failed_message": str(status_result["data"]["ex_data"].get(node_id, "")),
                    }
                }
            )
            event = WebhookEventType.TASK_FAILED.value
        else:
            output_details = taskflow.get_task_detail()
            data = {item["key"]: item["value"] for item in output_details.get("outputs", [])}
            extra_info.update(
                {
                    "outputs": data,
                }
            )
            event = WebhookEventType.TASK_FINISHED.value

        event_broadcast_signal.send(sender=event, scopes=scopes, extra_info=extra_info)
    except Exception as e:
        logger.exception(f"[send_task_message] task() send message({msg_type}) error: {e}")
    else:
        logger.info(f"[send_task_message] task() send message({msg_type}) success")


def _check_and_callback(task, *args, node_id=None, version=None, retry_reason=None, **kwargs):
    record = TaskCallBackRecord.objects.filter(task_id=task.id).first()
    if not record:
        return
    try:
        if not record.url:
            event_id = register_child_result(task.id, kwargs["task_success"], node_id, version, retry_reason)
            if event_id:
                transaction.on_commit(lambda: enqueue_child_callback(task.id, event_id), robust=True)
            return
        if (
            record.url
            and json.loads(record.extra_info).get("callback_version") == TaskCallBackRecord.CALLBACK_VERSION_V2
        ):
            # 检查任务的输出是否可以被json序列化，如果可以则将输出作为参数传给回调函数，否则不做处理
            try:
                task_outputs = task.get_task_detail()["outputs"]
                json.dumps(task_outputs)
                kwargs["task_outputs"] = task_outputs
            except Exception as e:
                logger.exception(f"[task {task.id}] outputs data serialize error: {e}")
        task_callback.apply_async(
            kwargs=dict(task_id=task.id, **kwargs),
            queue="task_callback",
            routing_key="task_callback",
        )
    except Exception as e:
        logger.exception(f"[_check_and_callback] task_callback delay error: {e}")


def _dispatch_auto_retry_node_task(root_pipeline_id, node_id, engine_ver, version=None):
    try:
        strategy = AutoRetryNodeStrategy.objects.get(root_pipeline_id=root_pipeline_id, node_id=node_id)
    except AutoRetryNodeStrategy.DoesNotExist:
        # auto retry not set
        return False

    # auto retry times exceed limit
    if strategy.retry_times + 1 > strategy.max_retry_times:
        return False

    try:
        source = {}
        if version:
            failure = State.objects.filter(
                root_id=root_pipeline_id, node_id=node_id, version=version, name=bamboo_engine_states.FAILED
            ).first()
            if failure is None:
                return False
            source = {"headers": {"sops_auto_retry": {"version": version, "archived_time": str(failure.archived_time)}}}
        queue = VERSIONED_RETRY_QUEUE if version else "node_auto_retry"
        auto_retry_node.apply_async(
            kwargs={
                "taskflow_id": strategy.taskflow_id,
                "root_pipeline_id": root_pipeline_id,
                "node_id": node_id,
                "retry_times": strategy.retry_times,
                "engine_ver": engine_ver,
            },
            **source,
            queue=queue,
            routing_key=queue,
            countdown=strategy.interval,
        )
    except Exception:
        logger.exception("auto retry dispatch failed, root_pipeline_id: %s, node_id: %s" % (root_pipeline_id, node_id))
        return False

    return True


@receiver(post_pipeline_finish, sender=PipelineInstance)
def pipeline_finish_handler(sender, instance_id, **kwargs):
    _finish_taskflow_and_send_signal(instance_id, taskflow_finished, True)


@receiver(post_pipeline_revoke, sender=PipelineInstance)
def pipeline_revoke_handler(sender, instance_id, **kwargs):
    _finish_taskflow_and_send_signal(instance_id, taskflow_revoked)


@receiver(activity_failed)
def pipeline_fail_handler(sender, pipeline_id, pipeline_activity_id, **kwargs):
    auto_retry_dispatched = _dispatch_auto_retry_node_task(
        root_pipeline_id=pipeline_id, node_id=pipeline_activity_id, engine_ver=EngineConfig.ENGINE_VER_V1
    )

    if auto_retry_dispatched:
        return

    _send_node_fail_message(node_id=pipeline_activity_id, pipeline_id=pipeline_id)


def _node_timeout_info_update(redis_inst, to_state, node_id, version):
    key = f"{node_id}_{version}"
    if to_state == bamboo_engine_states.RUNNING:
        now = datetime.datetime.now()
        timeout_qs = TimeoutNodeConfig.objects.filter(node_id=node_id).only("timeout")
        if not timeout_qs:
            return
        timeout_time = (now + datetime.timedelta(seconds=timeout_qs[0].timeout)).timestamp()
        redis_inst.zadd(settings.EXECUTING_NODE_POOL, mapping={key: timeout_time}, nx=True)
    elif to_state in [bamboo_engine_states.FAILED, bamboo_engine_states.FINISHED, bamboo_engine_states.SUSPENDED]:
        redis_inst.zrem(settings.EXECUTING_NODE_POOL, key)


def handle_failed_node(node_id, root_id, version):
    auto_retry_dispatched = _dispatch_auto_retry_node_task(
        root_pipeline_id=root_id, node_id=node_id, engine_ver=EngineConfig.ENGINE_VER_V2, version=version
    )
    if not auto_retry_dispatched:
        _send_node_fail_message(node_id=node_id, pipeline_id=root_id, version=version)
        send_task_message(pipeline_id=root_id, node_id=node_id, msg_type=ATOM_FAILED)


@receiver(post_set_state)
def bamboo_engine_eri_post_set_state_handler(sender, node_id, to_state, version, root_id, parent_id, loop, **kwargs):
    if to_state == bamboo_engine_states.FAILED:
        pending = timeout_skip.get()
        if pending and pending["node_id"] == node_id:
            pending.update(root_id=root_id, version=version)
        else:
            transaction.on_commit(lambda: handle_failed_node(node_id, root_id, version), robust=True)

    elif to_state == bamboo_engine_states.REVOKED and node_id == root_id:
        try:
            pipeline_revoke.send(sender=Pipeline, root_pipeline_id=root_id)
        except Exception:
            logger.exception("taskflow_revoked send error")

        _finish_taskflow_and_send_signal(root_id, taskflow_revoked)
    elif to_state == bamboo_engine_states.FINISHED and node_id == root_id:
        try:
            pipeline_end.send(sender=Pipeline, root_pipeline_id=root_id)
        except Exception:
            logger.exception("pipeline_end send error")
        send_task_message(pipeline_id=root_id, node_id=node_id, msg_type=TASK_FINISHED)

    try:
        _node_timeout_info_update(settings.redis_inst, to_state, node_id, version)
    except Exception:
        logger.exception("node_timeout_info_update error")


def _report_interrupt_event(name, content, dimension):
    if not env.BK_MONITOR_REPORT_ENABLE:
        return
    reporter = MonitorReporter(
        data_id=env.BK_MONITOR_REPORT_DATA_ID,
        access_token=env.BK_MONITOR_REPORT_ACCESS_TOKEN,
        target=env.BK_MONITOR_REPORT_TARGET,
        url=env.BK_MONITOR_REPORT_URL,
    )
    reporter.report_event(name=name, content=content, dimension=dimension)


@receiver(execute_interrupt)
def execute_interrupt_handler(sender, event, **kwargs):
    _report_interrupt_event(
        name="execute_interrupt",
        content="node({}) execute interrupt".format(event.node_id),
        dimension={"name": event.name, "process_id": event.process_id, "traceback": event.exception_traceback},
    )


@receiver(schedule_interrupt)
def schedule_interrupt_handler(sender, event, **kwargs):
    _report_interrupt_event(
        name="schedule_interrupt",
        content="node({}) schedule interrupt".format(event.node_id),
        dimension={"name": event.name, "process_id": event.process_id, "traceback": event.exception_traceback},
    )


@receiver(pre_service_execute)
@receiver(pre_service_schedule)
def prepare_service_inputs(sender, service, data, parent_data, **kwargs):
    # 两个信号均接收本次调用的 DataObject 副本，重试和回调重新读取旧数据时也会补齐。
    parent_data.inputs["tenant_id"] = resolve_task_tenant(parent_data.get_one_of_inputs("tenant_id"))
    if "__executor_proxy" in data.inputs:
        parent_data.inputs.executor = data.inputs.__executor_proxy
