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
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from celery import Celery
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from pipeline.eri.models import State
from pipeline.models import PipelineInstance

from gcloud.taskflow3.celery import settings as queue_settings
from gcloud.taskflow3.celery import tasks
from gcloud.taskflow3.models import AutoRetryNodeStrategy, TaskFlowInstance
from gcloud.taskflow3.signals import handlers


@override_settings(redis_inst=None, REQUEST_RETRY_NUMBER=2)
class AutoRetryNodeTestCase(TestCase):
    def setUp(self):
        cache.clear()
        pipeline = PipelineInstance.objects.create(instance_id="root")
        with patch("gcloud.analysis_statistics.signals.handlers.taskflowinstance_post_save_statistics_task.delay"):
            task = TaskFlowInstance.objects.create(pipeline_instance=pipeline, current_flow="execute_task")
        self.strategy = AutoRetryNodeStrategy.objects.create(
            taskflow_id=task.id, root_pipeline_id="root", node_id="node", max_retry_times=2
        )
        self.args = dict(
            taskflow_id=task.id, root_pipeline_id="root", node_id="node", retry_times=0, engine_ver=2, version="failed"
        )
        self.state = State.objects.create(root_id="root", node_id="node", name="FAILED", version="failed")
        self.lock = self.enterContext(patch.object(tasks, "redis_lock", return_value=nullcontext((True, None))))
        self.ready = self.enterContext(patch.object(tasks, "_ensure_node_can_retry", return_value=True))
        self.notify = self.enterContext(patch.object(handlers, "_send_node_fail_message"))
        self.message = self.enterContext(patch.object(handlers, "send_task_message"))
        self.enqueue = self.enterContext(patch.object(tasks.auto_retry_node, "apply_async"))
        self.dispatch = self.enterContext(
            patch.object(tasks.NodeCommandDispatcher, "dispatch", return_value={"result": True})
        )

    def consume(self, message):
        # Celery 协议 2 的 worker 将自定义头展开到 request。
        self.assertEqual(
            set(message["kwargs"]), {"taskflow_id", "root_pipeline_id", "node_id", "retry_times", "engine_ver"}
        )
        tasks.auto_retry_node.push_request(**message["headers"])
        try:
            tasks.auto_retry_node.run(**message["kwargs"])
        finally:
            tasks.auto_retry_node.pop_request()

    def test_lock_fetch_fail(self):
        self.lock.return_value = nullcontext((False, None))
        tasks.auto_retry_node(**self.args)
        self.ready.assert_not_called()
        self.enqueue.assert_called_once()
        self.notify.assert_not_called()

    def test_node_can_not_retry(self):
        self.ready.return_value = False
        tasks.auto_retry_node(**self.args)
        self.dispatch.assert_not_called()
        self.consume(self.enqueue.call_args.kwargs)
        self.consume(self.enqueue.call_args.kwargs)
        self.notify.assert_called_once_with("node", "root", version="failed", retry_reason="wait_exhausted")
        self.message.assert_called_once()

    def test_success(self):
        self.ready.side_effect = [False, True]
        tasks.auto_retry_node(**self.args)
        self.consume(self.enqueue.call_args.kwargs)
        self.dispatch.assert_called_once_with(command="retry", operator="system", inputs={})
        self.strategy.refresh_from_db()
        self.assertEqual(self.strategy.retry_times, 1)
        self.notify.assert_not_called()

    def test_rejected_does_not_count_and_notifies_once(self):
        self.dispatch.return_value = {"result": False}
        tasks.auto_retry_node(**self.args)
        tasks.auto_retry_node(**self.args)
        self.strategy.refresh_from_db()
        self.assertEqual(self.strategy.retry_times, 0)
        self.notify.assert_called_once()
        self.dispatch.assert_called_once()

    def test_fast_failure_and_stale_message(self):
        self.dispatch.side_effect = lambda **kw: {
            "result": bool(State.objects.filter(pk=self.state.pk).update(version="next"))
        }
        tasks.auto_retry_node(**self.args)
        tasks.auto_retry_node(**self.args)
        self.args["version"] = "next"
        tasks.auto_retry_node(**self.args)
        self.assertEqual(self.dispatch.call_count, 2)
        self.strategy.refresh_from_db()
        self.assertEqual(self.strategy.retry_times, 2)

    def test_delayed_retry_cannot_claim_another_failure_of_same_version(self):
        self.ready.return_value = False
        tasks.auto_retry_node(**self.args)
        delayed = self.enqueue.call_args.kwargs
        self.assertEqual(delayed["queue"], "node_auto_retry_v2")
        self.assertEqual(delayed["routing_key"], "node_auto_retry_v2")
        State.objects.filter(pk=self.state.pk).update(archived_time=timezone.now())
        self.ready.return_value = True
        self.consume(delayed)
        self.dispatch.assert_not_called()
        self.notify.assert_not_called()
        tasks.auto_retry_node(**self.args)
        self.dispatch.assert_called_once()

    def test_legacy_task_message_without_version(self):
        self.args.pop("version")
        tasks.auto_retry_node(**self.args)
        tasks.auto_retry_node(**self.args)
        self.dispatch.assert_called_once()
        self.strategy.refresh_from_db()
        self.assertEqual(self.strategy.retry_times, 1)

    def test_auto_retry_does_not_skip_timeout_cleanup(self):
        with self.captureOnCommitCallbacks(execute=True), patch.object(
            handlers, "_node_timeout_info_update"
        ) as cleanup:
            handlers.bamboo_engine_eri_post_set_state_handler(None, "node", "FAILED", "failed", "root", "root", 1)
        cleanup.assert_called_once()
        message = self.enqueue.call_args.kwargs
        self.assertEqual(message["queue"], "node_auto_retry_v2")
        self.assertEqual(message["routing_key"], "node_auto_retry_v2")
        self.assertEqual(message["headers"]["sops_auto_retry"]["version"], "failed")
        State.objects.filter(pk=self.state.pk).update(version="later")
        self.consume(message)
        self.dispatch.assert_not_called()

    def test_apply_headers_preserve_failure_and_wait_limit(self):
        self.ready.return_value = False
        headers = {"sops_auto_retry": {"version": "failed", "wait_times": 2}}
        self.args.pop("version")
        tasks.auto_retry_node.apply(kwargs=self.args, headers=headers, throw=True)
        self.enqueue.assert_not_called()
        self.notify.assert_called_once()

    def test_late_legacy_message_does_not_notify_new_failure(self):
        self.args.pop("version")
        self.strategy.retry_times = self.strategy.max_retry_times
        self.strategy.save()
        tasks.auto_retry_node(**self.args)
        self.notify.assert_not_called()
        self.dispatch.assert_not_called()

    def test_upgraded_workers_subscribe_only_to_corresponding_event_queues(self):
        with Celery("queue-test", broker="memory://", set_as_current=False) as app:
            app.conf.task_queues = queue_settings.CELERY_QUEUES
            queues = app.amqp.queues
            worker = SimpleNamespace(app=app)
            for legacy, expected in (
                ("task_callback", {"task_callback", "task_callback_v2"}),
                ("node_auto_retry", {"node_auto_retry", "node_auto_retry_v2"}),
                ("timeout_node_execute", {"timeout_node_execute"}),
            ):
                queues.select([legacy])
                queue_settings.subscribe_event_queues(worker)
                self.assertEqual(set(queues.consume_from), expected)
