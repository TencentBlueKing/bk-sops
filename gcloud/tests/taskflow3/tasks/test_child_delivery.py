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
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from bamboo_engine.eri import NodeType, ScheduleType
from cryptography.fernet import Fernet
from django.core.cache import cache
from django.db import transaction
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone
from pipeline.core.data.base import DataObject
from pipeline.eri.imp.service import ServiceWrapper
from pipeline.eri.models import CallbackData, ExecutionData, Process, Schedule, State
from pipeline.models import PipelineInstance

from gcloud.taskflow3.apis.django.v4.node_callback import node_callback
from gcloud.taskflow3.celery import tasks
from gcloud.taskflow3.domains import callback, node_timeout_strategy
from gcloud.taskflow3.domains.dispatchers import node
from gcloud.taskflow3.models import TaskCallBackRecord, TaskFlowInstance, TaskFlowRelation
from gcloud.taskflow3.signals import handlers
from gcloud.taskflow3.signals.handlers import _check_and_callback
from pipeline_plugins.components.collections.subprocess_plugin.v1_0_0 import SubprocessPluginService


@override_settings(redis_inst=None, REQUEST_RETRY_NUMBER=3)
class ChildDeliveryTest(TestCase):
    def setUp(self):
        cache.clear()
        self.enterContext(
            patch("gcloud.analysis_statistics.signals.handlers.taskflowinstance_post_save_statistics_task.delay")
        )
        self.parent = TaskFlowInstance.objects.create(
            current_flow="execute_task", pipeline_instance=PipelineInstance.objects.create(instance_id="root")
        )
        self.child = TaskFlowInstance.objects.create(
            current_flow="execute_task",
            is_child_taskflow=True,
            pipeline_instance=PipelineInstance.objects.create(instance_id="child"),
        )
        TaskFlowRelation.objects.create(
            parent_task_id=self.parent.pk, root_task_id=self.parent.pk, task_id=self.child.pk
        )
        self.record = TaskCallBackRecord.objects.create(
            task_id=self.child.pk,
            url="",
            extra_info=json.dumps(dict(node_id="parent", node_version="v", engine_ver=2, loop=1, start="pending")),
        )
        callback.BambooDjangoRuntime().set_execution_data_outputs("child", {})
        self.parent_state = State.objects.create(node_id="parent", root_id="root", name="RUNNING", version="v")
        self.child_state = State.objects.create(node_id="child", root_id="child", name="FINISHED", version="cv")
        self.lock = self.enterContext(patch.object(callback, "redis_lock", return_value=nullcontext((True, None))))
        self.enqueue = self.enterContext(patch.object(tasks.task_callback, "apply_async"))
        self.dispatch = self.enterContext(
            patch.object(node.NodeCommandDispatcher, "dispatch", return_value={"result": True})
        )

    def info(self):
        self.record.refresh_from_db()
        return json.loads(self.record.extra_info)

    def test_child_messages_leave_legacy_lookup_empty_and_allow_scanner_recovery(self):
        with self.captureOnCommitCallbacks(execute=True):
            _check_and_callback(self.child, task_success=True)
        event_id = next(iter(self.info()["events"]))
        expected = {"task_id": None, "child_task_id": self.child.id, "event_id": event_id, "retry_times": 0}
        self.assertEqual(self.enqueue.call_args.kwargs["kwargs"], expected)
        self.assertEqual(self.enqueue.call_args.kwargs["queue"], "task_callback_v2")
        self.assertEqual(self.enqueue.call_args.kwargs["routing_key"], "task_callback_v2")
        self.assertIsNone(TaskCallBackRecord.objects.filter(task_id=expected["task_id"]).first())
        tasks.review_child_callbacks()
        self.assertEqual(self.enqueue.call_count, 2)
        self.assertEqual(self.enqueue.call_args.kwargs["kwargs"], expected)
        self.dispatch.side_effect = [
            {"result": False, "message": "Schedule matching query does not exist."},
            {"result": True},
        ]
        tasks.task_callback(**expected)
        expected["retry_times"] = 1
        self.assertEqual(self.enqueue.call_args.kwargs["kwargs"], expected)
        tasks.review_child_callbacks()
        self.assertEqual(self.enqueue.call_args.kwargs["kwargs"], expected)
        self.assertTrue(tasks.task_callback(**expected))
        tasks.task_callback(**expected)
        self.assertEqual(self.dispatch.call_count, 2)
        self.assertTrue(self.info()["task_success"])

    def test_child_message_cannot_use_url_or_conflicting_ids(self):
        event_id = callback.register_child_result(self.child.id, True)
        self.assertFalse(tasks.task_callback(self.child.id, child_task_id=self.child.id, event_id=event_id))
        self.assertFalse(tasks.task_callback(None, child_task_id=self.child.id))
        self.record.url = "https://example.invalid/"
        self.record.save(update_fields=["url"])
        with patch.object(callback.TaskCallBacker, "_url_callback") as external:
            self.assertFalse(tasks.task_callback(None, child_task_id=self.child.id, event_id=event_id))
            external.assert_not_called()
        self.dispatch.assert_not_called()

    def test_early_callback_missing_process_then_schedule_and_duplicate(self):
        self.dispatch.side_effect = [
            {"result": False, "message": "can not find sleep process with current node id: parent"},
            {"result": False, "message": "Schedule matching query does not exist."},
            {"result": True},
        ]
        with self.captureOnCommitCallbacks(execute=True):
            _check_and_callback(self.child, task_success=True)
            self.enqueue.assert_not_called()
        for _ in range(3):
            tasks.task_callback(**self.enqueue.call_args.kwargs["kwargs"])
        tasks.task_callback(**self.enqueue.call_args.kwargs["kwargs"])
        self.assertEqual(self.dispatch.call_count, 3)
        self.assertTrue(self.info()["task_success"])
        self.assertEqual(self.record.status, "success")

    def test_duplicate_queued_attempt_does_not_exhaust_retries(self):
        event_id = callback.register_child_result(self.child.id, True)
        self.dispatch.side_effect = [
            {"result": False, "message": "Schedule matching query does not exist."},
            {"result": True},
        ]
        for _ in range(5):
            tasks.task_callback(self.child.id, event_id=event_id, task_success=True)
        self.dispatch.assert_called_once()
        self.enqueue.assert_called_once()
        self.assertTrue(tasks.task_callback(**self.enqueue.call_args.kwargs["kwargs"]))

    def test_legacy_worker_writeback_never_replayed(self):
        event_id = callback.register_child_result(self.child.id, True)
        self.record.extra_info = json.dumps({**self.info(), "task_success": True, "event_id": event_id})
        self.record.status = "success"
        self.record.save()
        tasks.review_child_callbacks()
        tasks.task_callback(self.child.id, event_id=event_id, task_success=True)
        self.enqueue.assert_not_called()
        self.dispatch.assert_not_called()
        self.assertEqual(self.info()["events"][event_id]["state"], "unknown")

    def test_lookup_failure_before_dispatch_can_retry(self):
        event_id = callback.register_child_result(self.child.id, True)
        with patch.object(callback.BambooDjangoRuntime, "get_state_or_none", side_effect=callback.OperationalError):
            tasks.task_callback(self.child.id, event_id=event_id, task_success=True)
        self.dispatch.assert_not_called()
        self.assertTrue(tasks.task_callback(**self.enqueue.call_args.kwargs["kwargs"]))
        self.dispatch.assert_called_once()

    def test_lost_first_signal_and_lock_contention(self):
        tasks.review_child_callbacks()
        self.lock.return_value = nullcontext((False, None))
        tasks.task_callback(**self.enqueue.call_args.kwargs["kwargs"])
        self.dispatch.assert_not_called()
        self.lock.return_value = nullcontext((True, None))
        tasks.task_callback(**self.enqueue.call_args.kwargs["kwargs"])
        self.dispatch.assert_called_once()
        tasks.review_child_callbacks()
        self.assertEqual(self.enqueue.call_count, 2)

    def test_legacy_success_then_duplicate_finish_signal(self):
        self.record.extra_info = json.dumps({**self.info(), "task_success": True})
        self.record.status = "success"
        self.record.save()
        with self.captureOnCommitCallbacks(execute=True):
            _check_and_callback(self.child, task_success=True)
        self.enqueue.assert_not_called()
        self.assertNotIn("events", self.info())

    def test_legacy_success_after_delivered_failure(self):
        self.record.extra_info = json.dumps({**self.info(), "task_success": False})
        self.record.status = "success"
        self.record.save()
        self.assertTrue(tasks.task_callback(self.child.id, task_success=True))
        tasks.task_callback(self.child.id, task_success=False)
        tasks.task_callback(self.child.id, task_success=True)
        self.dispatch.assert_called_once()
        self.assertTrue(self.info()["task_success"])

    def test_legacy_failure_needs_a_current_source(self):
        State.objects.filter(pk=self.child_state.pk).update(name="RUNNING")
        tasks.task_callback(self.child.id, task_success=False)
        self.dispatch.assert_not_called()
        State.objects.create(root_id="child", node_id="failed", name="FAILED", version="fv")
        tasks.task_callback(self.child.id, task_success=False)
        self.dispatch.assert_called_once()
        self.assertEqual(next(iter(self.info()["events"].values()))["node_id"], "failed")

    def test_revoked_child_callback_can_retry_lock_and_fail_parent_node(self):
        State.objects.filter(pk=self.child_state.pk).update(name="REVOKED")
        event_id = callback.register_child_result(self.child.id, False)
        tasks.task_callback(self.child.id, event_id=event_id)
        payload = self.dispatch.call_args.kwargs["data"]
        service = SubprocessPluginService()
        self.assertTrue(ServiceWrapper(service).callback_lock_retryable(callback_data=payload))
        data = MagicMock()
        data.get_one_of_outputs.return_value = self.child.id
        self.assertFalse(service.plugin_schedule(data, None, payload))
        self.assertTrue(service.is_schedule_finished())

    def test_loop_reuses_parent_process_but_delivers_each_child_output_once(self):
        process = Process.objects.create(
            root_pipeline_id="root", current_node_id="parent", priority=1, pipeline_stack='["root"]'
        )
        self.enterContext(patch("bamboo_engine.engine.Engine.hook_dispatch"))
        dispatch = self.enterContext(patch.object(node.BambooDjangoRuntime, "schedule"))
        self.dispatch.side_effect = node.NodeCommandDispatcher(2, "parent").callback_v2
        runtime = callback.BambooDjangoRuntime()
        second = TaskFlowInstance.objects.create(
            current_flow="execute_task",
            is_child_taskflow=True,
            pipeline_instance=PipelineInstance.objects.create(instance_id="second"),
        )
        TaskFlowRelation.objects.create(parent_task_id=self.parent.pk, root_task_id=self.parent.pk, task_id=second.pk)
        TaskCallBackRecord.objects.create(
            task_id=second.pk, url="", extra_info=json.dumps({**self.info(), "node_version": "v2", "loop": 2})
        )
        State.objects.create(node_id="second", root_id="second", name="FINISHED", version="second-v")
        previous = None
        for iteration, (task, version) in enumerate(((self.child, "v"), (second, "v2")), 1):
            State.objects.filter(pk=self.parent_state.pk).update(version=version, loop=iteration)
            schedule = Schedule.objects.create(node_id="parent", version=version, type=1, process_id=process.id)
            runtime.set_execution_data_outputs(task.pipeline_instance.instance_id, {"answer": iteration})
            event = callback.register_child_result(task.pk, True)
            if previous:
                tasks.task_callback(self.child.pk, event_id=previous)
            self.assertTrue(tasks.task_callback(task.pk, event_id=event))
            payload = runtime.get_callback_data(dispatch.call_args.args[3]).data
            self.assertEqual(payload["task_id"], task.id)
            service = SubprocessPluginService()
            service.setup_runtime_attrs(id="parent", version=version, loop=iteration)
            service.logger = MagicMock()
            data = DataObject(inputs={}, outputs={"task_id": task.id})
            with patch.object(service.runtime, "get_data_outputs", return_value={"answer": "answer"}):
                self.assertTrue(service.plugin_schedule(data, None, payload))
            self.assertTrue(service.is_schedule_finished())
            self.assertEqual(data.get_one_of_outputs("answer"), iteration)
            runtime.finish_schedule(schedule.pk)
            previous = event
        self.assertEqual(dispatch.call_count, 2)
        self.assertEqual(CallbackData.objects.count(), 2)

    def test_child_finishes_before_slow_parent_registers_callback(self):
        process = Process.objects.create(root_pipeline_id="root", current_node_id="parent", priority=1, asleep=False)
        event = callback.register_child_result(self.child.pk, True)
        self.dispatch.return_value = {
            "result": False,
            "message": "can not find sleep process with current node id: parent",
        }
        tasks.task_callback(self.child.pk, event_id=event)
        for _ in range(3):
            tasks.task_callback(**self.enqueue.call_args.kwargs["kwargs"])
        deferred = self.enqueue.call_args.kwargs
        self.assertEqual(deferred["countdown"], 5)
        self.enqueue.reset_mock()
        tasks.review_child_callbacks()
        tasks.task_callback(**deferred["kwargs"])
        self.enqueue.assert_not_called()
        waiting = self.info()["events"][event]
        self.assertEqual(waiting["state"], "pending")
        Process.objects.filter(pk=process.id).update(asleep=True)
        Schedule.objects.create(node_id="parent", version="v", type=1, process_id=process.id)
        self.dispatch.reset_mock()
        self.dispatch.return_value = {"result": True}
        with patch.object(callback, "time", return_value=waiting["next_check"]):
            self.assertTrue(tasks.task_callback(**deferred["kwargs"]))
            tasks.task_callback(**deferred["kwargs"])
        self.dispatch.assert_called_once()

    def test_completed_child_waits_for_same_version_parent_resume(self):
        State.objects.filter(pk=self.parent_state.pk).update(name="SUSPENDED", started_time=timezone.now())
        event = callback.register_child_result(self.child.pk, True)
        for _ in range(5):
            tasks.task_callback(self.child.pk, event_id=event)
        self.assertEqual(self.info()["events"][event]["state"], "pending")
        self.assertEqual(self.info()["events"][event]["attempt"], 0)
        self.dispatch.assert_not_called()
        self.enqueue.assert_called_once()
        self.assertEqual(self.enqueue.call_args.kwargs["countdown"], 30)
        State.objects.filter(pk=self.parent_state.pk).update(name="RUNNING")
        # 定向消息丢失时，扫描也可在同一截止时间接续。
        due = self.info()["events"][event]["next_check"]
        with patch.object(tasks.time, "time", return_value=due), patch.object(callback, "time", return_value=due):
            tasks.review_child_callbacks()
            self.assertEqual(self.enqueue.call_count, 2)
            self.assertTrue(tasks.task_callback(**self.enqueue.call_args.kwargs["kwargs"]))
        tasks.task_callback(self.child.pk, event_id=event)
        self.dispatch.assert_called_once()

    def test_nested_failure_consumed_before_sender_returns_can_recover_both_parents(self):
        # 叶子失败已传播至中间层，最外层插件先于投递线程收到失败。
        self.parent.is_child_taskflow = True
        self.parent.save(update_fields=["is_child_taskflow"])
        top = TaskFlowInstance.objects.create(
            current_flow="execute_task", pipeline_instance=PipelineInstance.objects.create(instance_id="top")
        )
        TaskFlowRelation.objects.create(task_id=self.parent.id, parent_task_id=top.id, root_task_id=top.id)
        outer = TaskCallBackRecord.objects.create(
            task_id=self.parent.id,
            url="",
            extra_info=json.dumps(dict(node_id="outer", node_version="ov", engine_ver=2)),
        )
        State.objects.filter(pk=self.child_state.pk).update(name="RUNNING")
        State.objects.create(node_id="root", root_id="root", version="rv", name="RUNNING")
        State.objects.create(node_id="outer", root_id="top", version="ov", name="RUNNING")
        State.objects.filter(pk=self.parent_state.pk).update(name="FAILED")
        runtime = callback.BambooDjangoRuntime()
        for task, root, activity, version in (
            (self.child, "root", "parent", "v"),
            (self.parent, "top", "outer", "ov"),
        ):
            process = Process.objects.create(root_pipeline_id=root, current_node_id=activity, priority=1)
            Schedule.objects.create(node_id=activity, version=version, process_id=process.id, type=1)
            runtime.set_execution_data_outputs(activity, {"task_id": task.id, "ex_data": "failed"})
        self.record.extra_info = json.dumps({**self.info(), "task_success": False})
        self.record.save()
        event = callback.register_child_result(self.parent.pk, False, "parent", "v")

        def consume_before_reply(**kwargs):
            data = MagicMock()
            data.get_one_of_outputs.return_value = self.parent.pk
            self.assertFalse(SubprocessPluginService().plugin_schedule(data, None, kwargs["data"]))
            State.objects.filter(node_id="outer").update(name="FAILED")
            self.assertTrue(self.child.change_parent_task_node_state_to_running())
            self.assertEqual(runtime.get_state("parent").name, "RUNNING")
            self.assertEqual(runtime.get_state("outer").name, "RUNNING")
            return {"result": True}

        self.dispatch.side_effect = consume_before_reply
        self.assertTrue(tasks.task_callback(self.parent.pk, event_id=event))
        outer.refresh_from_db()
        self.assertNotIn("failure_event", json.loads(outer.extra_info))
        State.objects.filter(node_id="root").update(name="FINISHED")
        runtime.set_execution_data_outputs("root", {})
        self.dispatch.side_effect = None
        self.assertTrue(tasks.task_callback(self.parent.pk, task_success=True))
        self.assertEqual(self.dispatch.call_count, 2)

    def test_accepted_retry_then_success_restores_parent_once(self):
        State.objects.filter(pk=self.child_state.pk).update(name="RUNNING")
        failed = State.objects.create(root_id="child", node_id="n", name="FAILED", version="1")
        tasks.task_callback(self.child.id, task_success=False)
        State.objects.filter(pk=self.parent_state.pk).update(name="FAILED")
        process = Process.objects.create(root_pipeline_id="root", current_node_id="parent", priority=1)
        Schedule.objects.create(node_id="parent", version="v", type=1, expired=True, process_id=process.id)
        runtime = callback.BambooDjangoRuntime()
        runtime.set_execution_data_outputs("parent", {"task_id": self.child.pk, "ex_data": "failed"})
        self.child.has_node = MagicMock(return_value=True)

        def retry(*args, **kwargs):
            self.assertEqual(runtime.get_state("parent").name, "FAILED")
            State.objects.filter(pk=failed.pk).update(name="READY", version="2")
            return {"result": True}

        self.dispatch.side_effect = retry
        self.assertTrue(self.child.nodes_action("retry", "n", "op")["result"])
        self.assertEqual(runtime.get_state("parent").name, "RUNNING")
        self.assertNotIn("ex_data", runtime.get_execution_data_outputs("parent"))
        self.assertFalse(Schedule.objects.get(node_id="parent").expired)
        self.dispatch.side_effect = None
        State.objects.filter(pk=self.child_state.pk).update(name="FINISHED")
        self.assertTrue(tasks.task_callback(self.child.id, task_success=True))
        self.assertEqual(self.info()["last_failure"], "failed")
        self.assertTrue(self.info()["task_success"])

    def test_parent_recovery_requires_original_sleeping_process(self):
        State.objects.filter(pk=self.parent_state.pk).update(name="FAILED")
        runtime = callback.BambooDjangoRuntime()
        outputs = {"task_id": self.child.pk, "ex_data": "failed"}
        runtime.set_execution_data_outputs("parent", outputs)
        self.record.extra_info = json.dumps({**self.info(), "task_success": False})
        self.record.save()
        process = Process.objects.create(root_pipeline_id="root", current_node_id="parent", priority=1)
        schedule = Schedule.objects.create(node_id="parent", version="v", type=1, expired=True, process_id=process.id)
        for obj, fields in [
            (process, {"dead": True}),
            (process, {"frozen": True}),
            (process, {"suspended": True}),
            (process, {"asleep": False}),
            (process, {"root_pipeline_id": "other"}),
            (schedule, {"finished": True}),
            (schedule, {"process_id": -1}),
        ]:
            with self.subTest(fields=fields), transaction.atomic():
                type(obj).objects.filter(pk=obj.pk).update(**fields)
                self.assertFalse(self.child.change_parent_task_node_state_to_running())
                self.assertEqual(runtime.get_state("parent").name, "FAILED")
                self.assertEqual(runtime.get_execution_data_outputs("parent"), outputs)
                self.assertFalse(self.info()["task_success"])
                self.assertTrue(Schedule.objects.get(pk=schedule.pk).expired)
                transaction.set_rollback(True)

        Schedule.objects.filter(pk=schedule.pk).update(scheduling=True)
        self.assertFalse(tasks.task_callback(self.child.pk, task_success=True))
        self.dispatch.assert_not_called()
        self.assertEqual(runtime.get_state("parent").name, "FAILED")
        Schedule.objects.filter(pk=schedule.pk).update(scheduling=False)
        self.assertTrue(tasks.task_callback(**self.enqueue.call_args.kwargs["kwargs"]))
        self.assertEqual(runtime.get_state("parent").name, "RUNNING")
        self.dispatch.assert_called_once()

    def test_review_rotates_and_skips_normal_waiting(self):
        State.objects.filter(pk=self.child_state.pk).update(name="RUNNING")
        tasks.review_child_callbacks()
        self.enqueue.assert_not_called()
        State.objects.create(root_id="child", node_id="n", name="FAILED", version="1")
        tasks.review_child_callbacks()
        self.enqueue.assert_called_once()
        tasks.task_callback(**self.enqueue.call_args.kwargs["kwargs"])
        self.assertFalse(self.info()["task_success"])
        tasks.review_child_callbacks()
        self.enqueue.assert_called_once()

    def test_review_returns_to_pending_callback_under_continuous_insertions(self):
        def append_batch(first):
            TaskFlowRelation.objects.bulk_create(
                [
                    TaskFlowRelation(task_id=i, root_task_id=self.parent.id, parent_task_id=self.parent.id)
                    for i in range(first, first + 100)
                ]
            )

        append_batch(1000)
        tasks.review_child_callbacks()
        self.enqueue.assert_called_once()
        append_batch(2000)
        tasks.review_child_callbacks()
        self.enqueue.assert_called_once()
        append_batch(3000)
        tasks.review_child_callbacks()
        self.assertEqual(self.enqueue.call_count, 2)
        self.assertEqual(len(self.info()["events"]), 1)

    def test_wait_exhausted_with_strategy_persists_reason(self):
        State.objects.filter(pk=self.child_state.pk).update(name="RUNNING")
        State.objects.create(root_id="child", node_id="n", name="FAILED", version="1")
        tasks.AutoRetryNodeStrategy.objects.create(taskflow_id=self.child.id, root_pipeline_id="child", node_id="n")
        with patch.object(handlers, "send_task_message"), patch.object(
            tasks, "redis_lock", return_value=nullcontext((True, None))
        ), patch.object(tasks, "_ensure_node_can_retry", return_value=False):
            tasks.auto_retry_node(self.child.id, "child", "n", 0, 2, version="1", wait_times=3)
        event = next(iter(self.info()["events"].values()))
        self.assertEqual(event["retry_reason"], "wait_exhausted")
        tasks.review_child_callbacks()
        self.enqueue.assert_called_once()

    def test_conflicting_relations_are_not_dispatched(self):
        TaskFlowRelation.objects.create(task_id=self.child.id, parent_task_id=999, root_task_id=999)
        event = callback.register_child_result(self.child.id, True)
        tasks.task_callback(self.child.id, event_id=event)
        self.dispatch.assert_not_called()
        self.assertEqual(self.info()["events"][event]["state"], "unknown")

    def test_interrupted_claims_turn_unknown(self):
        event_id = callback.register_child_result(self.child.id, True)
        info = self.info()
        info["operation"] = {"started": 1, "action": "skip"}
        info["events"][event_id].update(state="sending", started=1)
        self.record.extra_info = json.dumps(info)
        self.record.save()
        tasks.review_child_callbacks()
        info = self.info()
        self.assertNotIn("operation", info)
        self.assertEqual(info["last_operation"]["reason"], "operation_timeout")
        self.assertEqual(info["events"][event_id]["state"], "unknown")
        self.enqueue.assert_not_called()

    def test_old_failure_expires_at_schedule(self):
        State.objects.filter(pk=self.child_state.pk).update(name="RUNNING")
        failure = State.objects.create(root_id="child", node_id="n", name="FAILED", version="1")
        tasks.task_callback(self.child.id, task_success=False)
        payload = self.dispatch.call_args.kwargs["data"]
        service = SubprocessPluginService()
        self.assertTrue(ServiceWrapper(service).callback_lock_retryable(callback_data=payload))
        State.objects.filter(pk=failure.pk).update(name="RUNNING", version="2")
        data = MagicMock()
        data.get_one_of_outputs.return_value = self.child.id
        self.assertTrue(service.plugin_schedule(data, None, payload))
        self.assertEqual(ServiceWrapper(service).schedule_type(), ScheduleType.MULTIPLE_CALLBACK)
        self.assertFalse(service.is_schedule_finished())
        self.assertEqual(self.info()["events"][payload["event_id"]]["state"], "stale")
        self.assertNotIn("failure_event", self.info())

    def test_slow_failure_schedule_does_not_exhaust_success(self):
        State.objects.filter(pk=self.child_state.pk).update(name="RUNNING")
        failure = State.objects.create(root_id="child", node_id="n", name="FAILED", version="1")
        tasks.task_callback(self.child.id, task_success=False)
        payload = self.dispatch.call_args.kwargs["data"]
        failure.delete()
        State.objects.filter(pk=self.child_state.pk).update(name="FINISHED")
        event_id = callback.register_child_result(self.child.id, True)
        for _ in range(5):
            tasks.review_child_callbacks()
            tasks.task_callback(**self.enqueue.call_args.kwargs["kwargs"])
        self.assertEqual(self.info()["events"][event_id]["attempt"], 0)
        self.dispatch.assert_called_once()
        data = MagicMock()
        data.get_one_of_outputs.return_value = self.child.id
        self.enqueue.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            SubprocessPluginService().plugin_schedule(data, None, payload)
        self.enqueue.assert_called_once()
        self.assertTrue(tasks.task_callback(**self.enqueue.call_args.kwargs["kwargs"]))
        self.assertEqual(self.dispatch.call_count, 2)

    def test_output_row_required_but_empty_output_allowed(self):
        ExecutionData.objects.filter(node_id="child").delete()
        tasks.task_callback(self.child.id, task_success=True)
        self.dispatch.assert_not_called()
        callback.BambooDjangoRuntime().set_execution_data_outputs("child", {})
        tasks.task_callback(**self.enqueue.call_args.kwargs["kwargs"])
        self.dispatch.assert_called_once()

    def test_previous_start_matches_legacy_record_only_for_same_version(self):
        service = MagicMock(id="parent", version="v", loop=1)
        self.record.extra_info = json.dumps(dict(node_id="parent", node_version="v", engine_ver=2))
        self.record.save()
        self.assertEqual(SubprocessPluginService._previous_start(service, self.parent.id), self.record)
        service.version = "next"
        self.assertIsNone(SubprocessPluginService._previous_start(service, self.parent.id))

    def test_previous_start_uses_latest_unknown(self):
        service = MagicMock(id="parent", version="new", loop=1)
        info = self.info()
        self.record.extra_info = json.dumps({**info, "start": "started"})
        self.record.save()
        TaskFlowRelation.objects.create(task_id=1001, root_task_id=self.parent.pk, parent_task_id=self.parent.pk)
        newer = TaskCallBackRecord.objects.create(
            task_id=1001, url="", extra_info=json.dumps({**info, "start": "unknown"})
        )
        self.assertEqual(SubprocessPluginService._previous_start(service, self.parent.id), newer)

    def test_timeout_skip_defers_failure_until_rejection(self):
        State.objects.filter(pk=self.child_state.pk).update(name="RUNNING")
        failed = State.objects.create(root_id="child", node_id="n", name="FAILED", version="f")
        strategy = node_timeout_strategy.ForcedFailAndSkipStrategy()
        with patch.object(handlers, "handle_failed_node") as notify:
            for accepted in [True, False]:

                def action(command, *args, **kwargs):
                    if command == "forced_fail":
                        handlers.bamboo_engine_eri_post_set_state_handler(None, "n", "FAILED", "f", "child", "", 1)
                        return {"result": True}
                    notify.assert_not_called()
                    return {"result": accepted}

                self.child.nodes_action = action
                self.assertEqual(strategy.deal_with_timeout_node(self.child, failed.node_id)["result"], accepted)
            notify.assert_called_once_with(node_id="n", root_id="child", version="f")

    def test_timeout_never_redispatched(self):
        event_id = callback.register_child_result(self.child.id, True)
        self.dispatch.side_effect = TimeoutError()
        for _ in range(2):
            tasks.task_callback(self.child.id, event_id=event_id)
        self.dispatch.assert_called_once()
        self.assertEqual(self.info()["events"][event_id]["state"], "unknown")
        tasks.review_child_callbacks()
        self.enqueue.assert_not_called()

    def test_exhaustion_and_missing_record(self):
        self.assertIsNone(tasks.task_callback(-1))
        event_id = callback.register_child_result(self.child.id, True)
        self.dispatch.return_value = {"result": False, "message": "Schedule matching query does not exist."}
        tasks.task_callback(self.child.id, event_id=event_id, retry_times=3)
        self.assertEqual(self.info()["events"][event_id]["state"], "exhausted")
        self.assertEqual(self.info()["events"][event_id]["last_error"], "schedule_not_found")
        self.assertEqual(self.record.status, "fail")

    def test_stale_failure_after_success(self):
        state = State.objects.create(root_id="child", node_id="n", version="1", name="FAILED")
        event_id = callback.register_child_result(self.child.id, False, "n", "1")
        state.delete()
        tasks.task_callback(self.child.id, event_id=callback.register_child_result(self.child.id, True))
        tasks.task_callback(self.child.id, event_id=event_id)
        self.assertTrue(self.info()["task_success"])
        self.assertEqual(self.info()["events"][event_id]["state"], "stale")
        self.assertEqual(self.record.status, "success")
        self.dispatch.assert_called_once()

    def test_start_rejected_unknown_and_already_progressed(self):
        service = MagicMock(id="parent", loop=1, version="next")
        data = MagicMock()
        with patch.object(self.child, "task_action", return_value={"result": False, "message": "error"}):
            self.assertTrue(SubprocessPluginService._start_child(service, self.child, "op", data))
            self.child_state.delete()
            self.assertFalse(SubprocessPluginService._start_child(service, self.child, "op", data))
            self.assertEqual(self.info()["start"], "rejected")
            Process.objects.create(root_pipeline_id="child", priority=1)
            self.assertFalse(SubprocessPluginService._start_child(service, self.child, "op", data))
            self.assertEqual(self.info()["start"], "unknown")
            self.assertEqual(SubprocessPluginService._previous_start(service, self.parent.id), self.record)
            data.set_outputs.assert_any_call("task_id", self.child.id)

    def test_child_action_rejected_then_fast_failure(self):
        self.child_state.name = "RUNNING"
        self.child_state.save()
        failed = State.objects.create(node_id="n", root_id="child", version="1", name="FAILED")
        self.parent_state.name = "FAILED"
        self.parent_state.save()
        self.record.extra_info = json.dumps({**self.info(), "task_success": False})
        self.record.save()
        self.child.has_node = MagicMock(return_value=True)
        self.dispatch.return_value = {"result": False}
        with patch.object(self.child, "change_parent_task_node_state_to_running") as wake:
            self.assertFalse(self.child.nodes_action("skip", "n", "op")["result"])
            wake.assert_not_called()

        def fail_again(*args, **kwargs):
            self.assertIn("operation", self.info())
            failed.version = "2"
            failed.save()
            event = callback.register_child_result(self.child.pk, False, "n", "2")
            tasks.task_callback(self.child.pk, event_id=event)
            self.assertEqual(self.info()["events"][event]["state"], "pending")
            return {"result": True}

        self.dispatch.side_effect = fail_again
        self.assertTrue(self.child.nodes_action("retry", "n", "op")["result"])
        self.parent_state.refresh_from_db()
        self.assertEqual(self.parent_state.name, "FAILED")
        self.assertNotIn("operation", self.info())


class EntryGuardTest(TestCase):
    def test_gateway_and_appointment_guards(self):
        dispatcher = node.NodeCommandDispatcher(2, "node")
        with patch.object(node, "BambooDjangoRuntime") as runtime, patch.object(node, "bamboo_engine_api") as api:
            runtime.return_value.get_node.return_value = SimpleNamespace(
                type=NodeType.ConditionalParallelGateway, targets={"a": "same", "b": "same"}, converge_gateway_id="end"
            )
            current = SimpleNamespace(name="FAILED", version="v", started_time=None)
            runtime.return_value.get_state_or_none.return_value = current
            for flows in (None, [], ["a", "a"], ["missing"], "a", [[]]):
                self.assertFalse(
                    dispatcher.dispatch("skip_cpg", "", flow_ids=flows, converge_gateway_id="end")["result"]
                )
            self.assertFalse(dispatcher.dispatch("skip_cpg", "", flow_ids=["a"], converge_gateway_id="other")["result"])
            api.skip_conditional_parallel_gateway.assert_not_called()
            dispatcher.dispatch("skip_cpg", "", flow_ids=["a", "b"], converge_gateway_id="end")
            api.skip_conditional_parallel_gateway.assert_called_once()
            for current.name in ("RUNNING", "LOOP_READY", "FAILED", "FINISHED"):
                self.assertFalse(dispatcher.dispatch("pause", "")["result"])
                self.assertFalse(dispatcher.dispatch("resume", "")["result"])
            current.name = "READY"
            current.started_time = "already started"
            self.assertFalse(dispatcher.dispatch("pause", "")["result"])
            current.started_time = None
            dispatcher.dispatch("pause", "")
            current.name = "SUSPENDED"
            dispatcher.dispatch("resume", "")
            api.pause_node_appoint.assert_called_once()
            api.resume_node_appoint.assert_called_once()

    def test_started_appointment_requires_engine_and_runtime_support(self):
        dispatcher = node.NodeCommandDispatcher(2, "node")
        with patch.object(node, "BambooDjangoRuntime") as runtime, patch.object(node, "bamboo_engine_api") as api:
            runtime.return_value.get_node.return_value = SimpleNamespace(type=NodeType.ServiceActivity)
            runtime.return_value.get_state_or_none.return_value = SimpleNamespace(name="SUSPENDED", started_time=1)
            with patch.object(node.Engine, "can_resume_started_appointment", None, create=True):
                self.assertFalse(dispatcher.dispatch("resume", "")["result"])
            with patch.object(node.Engine, "can_resume_started_appointment", create=True) as supported:
                supported.return_value = False
                self.assertFalse(dispatcher.dispatch("resume", "")["result"])
                api.resume_node_appoint.assert_not_called()
                supported.return_value = True
                dispatcher.dispatch("resume", "")
                supported.assert_called_with(runtime.return_value)
                api.resume_node_appoint.assert_called_once()

    def test_async_lookup_failure_rechecks_version_before_delivery(self):
        params = dict(engine_ver=2, node_id="node", node_version="v", callback_data={"value": 1})
        with patch.object(tasks.async_node_callback_retry, "apply_async") as enqueue, patch.object(
            node.NodeCommandDispatcher, "dispatch"
        ) as dispatch:
            with patch.object(tasks.BambooDjangoRuntime, "get_state_or_none", side_effect=callback.OperationalError):
                tasks.async_node_callback_retry(**params)
                tasks.async_node_callback_retry(**params, retry_times=3)
            enqueue.assert_called_once()
            State.objects.create(node_id="node", version="new", root_id="root", name="RUNNING")
            tasks.async_node_callback_retry(**enqueue.call_args.kwargs["kwargs"])
            dispatch.assert_not_called()
            enqueue.assert_called_once()

    def _callback_request(self, kind):
        cache.clear()
        State.objects.create(node_id="node", version="v", root_id="root", name="RUNNING")
        process = Process.objects.create(
            root_pipeline_id="root", current_node_id="node", priority=1, pipeline_stack='["root"]'
        )
        Schedule.objects.create(node_id="node", version="v", type=kind.value, process_id=process.id)
        key = Fernet.generate_key()
        token = Fernet(key).encrypt(b"2:node:v").decode()
        request = RequestFactory().post("/", data={"bit": 1}, content_type="application/json")
        self.enterContext(self.settings(CALLBACK_KEY=key))
        self.enterContext(patch("gcloud.taskflow3.apis.django.v4.node_callback.env.NODE_CALLBACK_RETRY_TIMES", 2))
        self.enterContext(patch("gcloud.taskflow3.apis.django.v4.node_callback.time.sleep"))
        self.enterContext(patch("bamboo_engine.engine.Engine.hook_dispatch"))
        return request, token

    def test_http_retries_transient_lookup_before_first_callback_write(self):
        request, token = self._callback_request(ScheduleType.CALLBACK)
        runtime = node.BambooDjangoRuntime()
        process = runtime.get_sleep_process_info_with_current_node_id("node")
        with patch.object(
            node.SingleCallbackRuntime,
            "get_sleep_process_info_with_current_node_id",
            side_effect=[callback.OperationalError("temporary db error"), process],
        ) as lookup, patch.object(node.SingleCallbackRuntime, "schedule") as send:
            response = node_callback(request, token)
        self.assertTrue(json.loads(response.content)["result"])
        self.assertEqual(lookup.call_count, 2)
        send.assert_called_once()
        self.assertEqual(CallbackData.objects.count(), 1)

    def test_multi_callback_never_retries_uncertain_send_based_on_exception_text(self):
        request, token = self._callback_request(ScheduleType.MULTIPLE_CALLBACK)
        with patch.object(
            node.SingleCallbackRuntime, "schedule", side_effect=callback.OperationalError("schedule does not exist")
        ) as send, patch.object(tasks.async_node_callback_retry, "apply_async") as enqueue:
            response = node_callback(request, token)
        self.assertFalse(json.loads(response.content)["result"])
        send.assert_called_once()
        enqueue.assert_not_called()
        self.assertEqual(CallbackData.objects.count(), 1)

    def test_real_callback_retries_process_then_schedule(self):
        cache.clear()
        State.objects.create(node_id="node", version="v", root_id="root", name="RUNNING")
        params = dict(engine_ver=2, node_id="node", node_version="v", callback_data={"value": 1})
        with patch.object(tasks.async_node_callback_retry, "apply_async") as enqueue:
            missing = tasks.async_node_callback_retry(**params)
            self.assertEqual(callback.get_callback_error_reason(missing), "sleep_process_missing")
            process = Process.objects.create(
                root_pipeline_id="root", current_node_id="node", priority=1, pipeline_stack='["root"]'
            )
            missing = tasks.async_node_callback_retry(**enqueue.call_args.kwargs["kwargs"])
            self.assertEqual(callback.get_callback_error_reason(missing), "schedule_not_found")
            self.assertEqual(enqueue.call_count, 2)
            Schedule.objects.create(node_id="node", version="v", type=1, process_id=process.id)
            with patch("bamboo_engine.engine.Engine.hook_dispatch"), patch.object(
                node.SingleCallbackRuntime, "schedule"
            ) as schedule:
                result = tasks.async_node_callback_retry(**enqueue.call_args.kwargs["kwargs"])
                self.assertTrue(result["result"], result)
                duplicate = tasks.async_node_callback_retry(**params)
                self.assertFalse(duplicate["result"])
                schedule.assert_called_once()
            self.assertEqual(CallbackData.objects.count(), 1)

    def test_v1_callback_uses_original_service(self):
        with patch.object(
            node.task_service, "callback", return_value=SimpleNamespace(result=True, message="ok")
        ) as send:
            dispatcher = node.NodeCommandDispatcher(1, "legacy")
            self.assertTrue(dispatcher.dispatch("callback", "", data={"key": 1})["result"])
            send.assert_called_once_with(act_id="legacy", data={"key": 1})

    def test_callback_write_failure_only_releases_proven_absent_row(self):
        cache.clear()
        runtime = node.SingleCallbackRuntime()
        Schedule.objects.create(node_id="node", version="v", type=1)
        with patch.object(node.BambooDjangoRuntime, "set_callback_data", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                runtime.set_callback_data("node", "v", {})
        runtime.set_callback_data("node", "v", {})
        cache.clear()
        with patch.object(node.BambooDjangoRuntime, "set_callback_data", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                runtime.set_callback_data("node", "v", {})
        with self.assertRaises(node.bamboo_exceptions.InvalidOperationError):
            runtime.set_callback_data("node", "v", {})
        self.assertEqual(CallbackData.objects.count(), 1)

    def test_single_and_multi_callback(self):
        cache.clear()
        runtime = node.SingleCallbackRuntime()
        for kind in [ScheduleType.CALLBACK, ScheduleType.MULTIPLE_CALLBACK]:
            Schedule.objects.create(node_id="node", version=kind.name, type=kind.value)
            runtime.set_callback_data("node", kind.name, {})
            if kind == ScheduleType.CALLBACK:
                with self.assertRaises(node.bamboo_exceptions.InvalidOperationError):
                    runtime.set_callback_data("node", kind.name, {})
            else:
                runtime.set_callback_data("node", kind.name, {})
        self.assertEqual(CallbackData.objects.count(), 3)
