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

import inspect
import json
from contextlib import nullcontext
from datetime import timedelta
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from celery.contrib.testing.app import TestApp as CeleryTestApp
from celery.contrib.testing.app import setup_default_app
from celery.contrib.testing.worker import start_worker
from celery.exceptions import Retry
from celery.result import allow_join_result
from celery.signals import task_postrun, task_prerun
from django.conf import settings
from django.db import OperationalError, connections
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.trace import SpanKind, StatusCode
from pipeline.eri.models import ExecutionHistory, State
from pipeline.models import PipelineInstance, Snapshot

from gcloud.analysis_statistics import execution_trace, tasks
from gcloud.analysis_statistics.models import TaskExecutionTrace
from gcloud.analysis_statistics.tasks import pipeline_archive_statistics_task, report_execution_trace
from gcloud.analysis_statistics.trace_context import bind_clocked_task, capture, eligible, start_options
from gcloud.clocked_task.models import ClockedTask
from gcloud.core.models import EnvironmentVariables, Project
from gcloud.taskflow3.celery.tasks import prepare_and_start_task
from gcloud.taskflow3.models import TaskCallBackRecord, TaskFlowInstance, TaskFlowRelation


def activity(code):
    return {"type": "ServiceActivity", "name": "节点", "component": {"code": code, "version": "v1.0"}}


class TraceFixtures:
    def setUp(self):
        execution_trace.breaker.succeeded()
        self.addCleanup(execution_trace.breaker.succeeded)
        self.start = timezone.now().replace(microsecond=0) - timedelta(days=3)
        self.project = Project.objects.create(name="test", bk_biz_id=2)
        self.request = SimpleNamespace(
            user=SimpleNamespace(username="user", tenant_id=self.project.tenant_id),
            app=SimpleNamespace(bk_app_code="ai-test"),
            META={"HTTP_TRACEPARENT": "00-" + "a" * 32 + "-" + "b" * 16 + "-01"},
            project=self.project,
        )
        self.task = self.create_task("root", {"job": activity("job"), "approval": activity("bk_approve_new")})

    def create_task(self, instance_id, activities, child=False):
        instance = PipelineInstance.objects.create(
            instance_id=instance_id,
            executor="op",
            name="task",
            creator="user",
            start_time=self.start,
            finish_time=self.start + timedelta(days=3),
            is_started=True,
            is_finished=True,
            execution_snapshot=Snapshot.objects.create_snapshot({"activities": activities}),
        )
        with patch("gcloud.analysis_statistics.signals.handlers.taskflowinstance_post_save_statistics_task.delay"):
            return TaskFlowInstance.objects.create(
                project=self.project,
                pipeline_instance=instance,
                create_method="api",
                is_child_taskflow=child,
                template_source="onetime",
                current_flow="finished",
            )

    def state(self, node, start, end, root="root", **kwargs):
        return State.objects.create(
            root_id=root,
            node_id=node,
            name="FINISHED",
            version="v" + node,
            started_time=self.start + timedelta(seconds=start),
            archived_time=self.start + timedelta(seconds=end),
            **kwargs,
        )

    def spans(self, context=None):
        return list(execution_trace.build_spans(self.task, context or {}, Resource({})))


@override_settings(TASK_EXECUTION_TRACE_ENABLED=True)
class TaskTraceWorkerTest(TraceFixtures, TransactionTestCase):
    def test_real_worker_keeps_winning_starter(self):
        self.run_start_race()

    def test_real_worker_combined_start_wins_against_reserved_split_start(self):
        self.run_start_race(combined_caller="ai-winner")

    def test_real_worker_split_start_wins_against_combined_start(self):
        self.run_start_race(combined_caller="ai-loser")

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_real_worker_accepts_legacy_start_without_tenant(self):
        self.run_start_race(legacy=True)

    @patch.dict(
        "os.environ",
        {
            "CELERY_BROKER_URL": "memory://",
            "CELERY_BROKER_READ_URL": "memory://",
            "CELERY_BROKER_WRITE_URL": "memory://",
            "CELERY_RESULT_BACKEND": "cache+memory://",
            "TEST_BROKER": "memory://",
            "BKAPP_TASK_TRACE_TOKEN": "dummy",
            "BKAPP_TASK_TRACE_DATA_ID": "1",
        },
    )
    @override_settings(TASK_TRACE_ENDPOINT="http://127.0.0.1:4317")
    @patch.object(execution_trace, "TaskSpanExporter")
    def run_start_race(self, factory, *, combined_caller=None, legacy=False):
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_started=False, is_finished=False)
        creator = combined_caller or "creator"
        self.request.app.bk_app_code = creator
        capture(self.request, task=self.task)
        # 两条消息都在引擎启动前准备好。分步请求已经预写保护，实际归属取决于消费结果。
        messages = []
        for caller, trace_id in (("ai-winner", "1"), ("ai-loser", "2")):
            self.request.app.bk_app_code = caller
            self.request.META["HTTP_TRACEPARENT"] = "00-" + trace_id * 32 + "-" + "3" * 16 + "-01"
            one_click = caller == combined_caller
            messages.append(start_options(self.request, task_id=None if one_click else self.task.pk))
        self.assertTrue(any("protected_until" in msg["headers"]["sops_start_context"] for msg in messages))
        queue = "sops_trace_test_" + uuid4().hex
        # 内存 Broker 在进程内共享，各用例给生产队列名附加唯一后缀，避免消费其他用例的消息。
        stats_queue = settings.ANALYSIS_STATISTICS_QUEUE + queue
        trace_queue = settings.TASK_TRACE_QUEUE + queue
        # SQLite 内存库跨线程可能没有共享表。单线程消费，主线程等待结果时借用测试连接。
        db = connections["default"]
        if db.vendor == "sqlite":
            db.inc_thread_sharing()
            self.addCleanup(db.dec_thread_sharing)

            def attach(**kwargs):
                connections["default"] = db

            def detach(**kwargs):
                del connections["default"]

        worker_threads = []

        def claim(action, username):
            worker_threads.append(get_ident())
            won = PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id, is_started=False).update(
                is_started=True
            )
            return {"result": bool(won)}

        self.state("job", 0, 20)
        self.state("approval", 20, 60)
        args = [self.task.pk, self.project.pk, "user", self.project.tenant_id]
        # 独立内存 Broker 与结果后端，走协议 2 的真实发布、线程消费和数据库提交。
        app = CeleryTestApp(
            broker="memory://",
            backend="cache+memory://",
            set_as_current=False,
            config={
                "task_default_queue": queue,
                "task_routes": {
                    pipeline_archive_statistics_task.name: {"queue": stats_queue},
                    report_execution_trace.name: {"queue": trace_queue},
                },
                "task_always_eager": False,
                "task_protocol": 2,
                "worker_enable_remote_control": False,
                "broker_transport_options": {"polling_interval": 0.05},
            },
        )
        results = []
        with setup_default_app(app):
            worker_task = app.tasks[prepare_and_start_task.name]
            archive = app.tasks[pipeline_archive_statistics_task.name]
            export = app.tasks[report_execution_trace.name]
            if db.vendor == "sqlite":
                for sender in (worker_task, archive, export):
                    for signal, receiver in ((task_prerun, attach), (task_postrun, detach)):
                        signal.connect(receiver, sender=sender, weak=False)
                        self.addCleanup(signal.disconnect, receiver, sender=sender)
            with patch("gcloud.taskflow3.celery.tasks.start_trace", return_value=nullcontext()), patch.object(
                TaskFlowInstance, "task_action", side_effect=claim
            ) as start:
                with start_worker(
                    app,
                    pool="threads",
                    concurrency=1,
                    perform_ping_check=False,
                    queues=[queue, stats_queue, trace_queue],
                    loglevel="ERROR",
                ), allow_join_result():
                    for index, options in enumerate(messages):
                        # 旧版消息不带租户和消息头，新版竞争请求仍须按真实启动结果判断。
                        if legacy and index == 1:
                            result = worker_task.apply_async(args=args[:3], queue=queue)
                        else:
                            result = worker_task.apply_async(args=args, queue=queue, **options)
                        results.append(result.get(timeout=10, propagate=False))
                    PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_finished=True)
                    exports = []

                    def publish(**kwargs):
                        exports.append(export.apply_async(**kwargs))

                    # 由归档任务实际投递导出，两条队列共用同一个线程 Worker。
                    with self.settings(TASK_TRACE_QUEUE=trace_queue), patch.object(
                        tasks, "report_execution_trace", apply_async=publish
                    ):
                        self.assertTrue(archive.delay("root").get(timeout=10))
                        self.assertEqual(len(exports), 1)
                        results.append(exports[0].get(timeout=10))
        self.assertEqual(results, [None, None, None])
        factory.return_value.send_batch.assert_called_once()
        job, approval, root = factory.return_value.send_batch.call_args.args[0]
        self.assertTrue(root.attributes["async_task.data_complete"])
        self.assertEqual(root.attributes["async_task.starter_app"], "ai-winner")
        self.assertEqual(job.parent.span_id, root.context.span_id)
        self.assertEqual(approval.attributes["node.category"], "approval")
        self.assertEqual(root.attributes["execute_time"], 20)
        self.assertEqual(root.attributes["agent.info.code"], "ai-winner")
        self.assertEqual(root.context.trace_id, int("1" * 32, 16))
        self.assertNotIn(get_ident(), worker_threads)
        self.assertEqual(start.call_count, 2)
        record = TaskExecutionTrace.objects.get(task=self.task)
        self.assertIsNotNone(record.reported_at)
        self.assertIsNone(record.starting_until)
        self.assertEqual(record.context.get("agent"), "ai-winner")
        self.assertEqual(record.context["starter_app"], "ai-winner")
        self.assertEqual(record.context["creator_app"], creator)
        self.assertEqual(record.context["trace_id"], "1" * 32)
        self.assertEqual(record.context["parent_id"], "3" * 16)


@override_settings(TASK_EXECUTION_TRACE_ENABLED=True, TASK_TRACE_AGENT_PLUGINS={"agent_tool"})
class TaskTraceTest(TraceFixtures, TestCase):
    def retry_due(self):
        past = timezone.now() - timedelta(seconds=1)
        TaskExecutionTrace.objects.filter(task=self.task).update(next_attempt_at=past, retry_after=past)

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    def test_legacy_message_requires_tenant_in_multi_tenant_mode(self):
        with patch.object(TaskFlowInstance, "task_action") as start, self.assertRaisesRegex(ValueError, "tenant"):
            prepare_and_start_task.apply(args=[self.task.pk, self.project.pk, "user"], throw=True)
        start.assert_not_called()

    @override_settings(TASK_TRACE_AGENT_APPS={})
    def test_shared_agent_must_be_mapped_and_have_upstream(self):
        from gcloud.analysis_statistics.trace_context import request_context

        self.state("job", 0, 0.8)
        self.state("approval", 1, 5)
        self.request.META["HTTP_X_AGENT_CODE"] = "ai-untrusted"
        for caller in ("bkaidev", "v_mcp_shared"):
            self.request.app.bk_app_code = caller
            attrs = self.spans(request_context(self.request))[-1].attributes
            self.assertNotIn("agent.info.code", attrs)
            self.assertFalse(attrs["async_task.agent_identified"])
            self.assertFalse(attrs["async_task.context_complete"])
            self.assertEqual(attrs["async_task.data_completeness"], "unknown")
            self.assertEqual(attrs["async_task.effective_duration_ms"], 800)
            self.assertEqual(attrs["execute_time"], 0)
        with self.settings(TASK_TRACE_AGENT_APPS={"v_mcp_shared": "ai-test"}):
            attrs = self.spans(request_context(self.request))[-1].attributes
            self.assertTrue(attrs["async_task.agent_identified"])
            self.assertTrue(attrs["async_task.data_complete"])
            self.assertEqual(attrs["agent.info.code"], "ai-test")
            self.request.META.pop("HTTP_TRACEPARENT")
            attrs = self.spans(request_context(self.request))[-1].attributes
            self.assertFalse(attrs["async_task.context_complete"])
            self.assertNotIn("async_task.upstream_trace_id", attrs)

    @override_settings(TASK_TRACE_AGENT_PLUGIN_PREFIXES=("aidev-",))
    def test_remote_agent_prefix_only_applies_to_remote_plugins(self):
        remote = activity("remote_plugin")
        remote["component"]["data"] = {"plugin_code": {"value": "aidev-demo"}}
        self.task = self.create_task("plugins", {"bot": remote, "local": activity("aidev-demo")})
        self.state("bot", 0, 4, "plugins")
        self.state("local", 4, 5.95, "plugins")
        bot, local, root = self.spans()
        self.assertTrue(bot.attributes["node.is_agent_call"])
        self.assertFalse(local.attributes["node.is_agent_call"])
        self.assertEqual(root.attributes["async_task.effective_duration_ms"], 1950)
        self.assertEqual(root.attributes["execute_time"], 1)
        with self.settings(TASK_TRACE_AGENT_PLUGIN_PREFIXES=()):
            self.assertEqual(self.spans()[-1].attributes["async_task.effective_duration_ms"], 5950)
        self.task.pipeline_instance.is_revoked = True
        self.assertEqual(self.spans()[-1].attributes["async_task.effective_duration_ms"], 0)

    def test_exclusive_branch_excludes_only_proven_unvisited_nodes(self):
        tree = {
            "gateways": {"choice": {"type": "ExclusiveGateway"}, "join": {"type": "ConvergeGateway"}},
            "activities": {"a": activity("job"), "b": activity("job"), "c": activity("job"), "after": activity("job")},
            "flows": {
                str(i): {"source": src, "target": dst}
                for i, (src, dst) in enumerate(
                    [("choice", "a"), ("choice", "b"), ("a", "join"), ("b", "c"), ("c", "join"), ("join", "after")]
                )
            },
        }
        self.task.pipeline_instance.execution_snapshot = Snapshot.objects.create_snapshot(tree)
        choice = self.state("choice", 0, 1)
        self.state("a", 1, 10)
        self.state("join", 10, 11)
        attrs = self.spans()[-1].attributes
        self.assertEqual(attrs["async_task.unvisited_node_count"], 2)
        self.assertEqual(attrs["async_task.unknown_node_count"], 1)
        self.assertEqual(attrs["async_task.data_completeness"], "unknown")
        self.state("after", 11, 12)
        attrs = self.spans()[-1].attributes
        self.assertTrue(attrs["async_task.data_complete"])
        self.assertEqual(attrs["async_task.effective_duration_ms"], 10000)
        choice.loop = 2
        choice.save()
        attrs = self.spans()[-1].attributes
        self.assertEqual(attrs["async_task.unvisited_node_count"], 0)
        self.assertEqual(attrs["async_task.unknown_node_count"], 2)
        self.assertEqual(attrs["async_task.data_completeness"], "incomplete")

    def test_raw_span_reconciliation_across_days(self):
        import sqlite3
        from pathlib import Path

        from gcloud.analysis_statistics.trace_context import request_context

        self.state("job", 0, 5)
        self.state("approval", 5, 86450)
        job, approval, root = self.spans(request_context(self.request))
        sql = (Path(__file__).resolve().parents[3] / "docs/design/task-execution-trace.sql").read_text()
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute(
            """CREATE TABLE task_spans (name, app_code, tenant_id, execution_id, finish_time_ms,
            upstream_trace_id, upstream_span_id, agent_code, executor, task_status, data_completeness,
            effective_duration_ms, node_count, node_execution_id)"""
        )

        def receive(span):
            a = span.attributes
            db.execute(
                "INSERT INTO task_spans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    span.name,
                    a["app_code"],
                    a["async_task.tenant_id"],
                    a["async_task.execution_id"],
                    a["async_task.finish_time_ms"],
                    a.get("async_task.upstream_trace_id"),
                    a.get("async_task.upstream_span_id"),
                    a["agent.info.code"],
                    a["agent.session.executor"],
                    a.get("async_task.status"),
                    a.get("async_task.data_completeness"),
                    a.get("async_task.effective_duration_ms"),
                    a.get("async_task.node_count"),
                    a.get("node.execution_id"),
                ),
            )

        def result():
            rows = db.execute(sql).fetchall()
            self.assertEqual(len(rows), 1)
            return rows[0][-2:]

        receive(job)
        self.assertEqual(result(), ("pending", None))
        receive(root)
        self.assertEqual(result(), ("partial", None))
        for span in (approval, job, root, approval):
            receive(span)
        self.assertEqual(result(), ("complete", 5000))
        db.execute("UPDATE task_spans SET effective_duration_ms=42 WHERE rowid=2")
        self.assertEqual(result(), ("conflict", None))

    @override_settings(TASK_TRACE_ENDPOINT="http://localhost:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace, "BATCH_SIZE", 1)
    @patch.object(execution_trace, "CHECKPOINT_BATCHES", 2)
    @patch.object(execution_trace, "TaskSpanExporter")
    def test_crash_after_confirmed_prefix_replays_only_remaining_summary(self, factory):
        self.state("job", 0, 20)
        self.state("approval", 20, 60)
        send = factory.return_value.send_batch
        send.side_effect = [None, None, SystemExit(), None]
        with self.assertRaises(SystemExit):
            report_execution_trace(self.task.pk)
        record = TaskExecutionTrace.objects.get(task=self.task)
        self.assertEqual(record.sent_batches, 2)
        self.assertIsNone(record.reported_at)
        record.lease_until = timezone.now() - timedelta(seconds=1)
        record.save(update_fields=["lease_until"])
        report_execution_trace(self.task.pk)
        spans = [call.args[0][0] for call in send.call_args_list]
        self.assertEqual(len(spans), 4)
        self.assertEqual(spans[2].name, "async_task.execution")
        self.assertEqual(spans[2].context.span_id, spans[3].context.span_id)
        record.refresh_from_db()
        self.assertIsNotNone(record.reported_at)

    def test_scope(self):
        for method, source, expected in [
            ("periodic", "onetime", False),
            ("periodic", "project", False),
            ("app", "onetime", True),
            ("app", "project", False),
            ("api", "common", True),
            ("mcp", "project", True),
            ("clocked", "project", True),
        ]:
            self.task.create_method = method
            self.task.template_source = source
            self.assertEqual(eligible(self.task), expected)
        self.task.is_child_taskflow = True
        self.assertFalse(eligible(self.task))

    def test_clocked_cross_day(self):
        clock = ClockedTask.objects.create(
            project_id=self.project.id, template_id=2, plan_start_time=self.start - timedelta(seconds=5), creator="user"
        )
        capture(self.request, clocked=clock)
        self.task.create_method = "clocked"
        bind_clocked_task(clock, self.task)
        ctx = TaskExecutionTrace.objects.get(task=self.task).context
        self.state("job", 0, 10)
        self.state("approval", 10, 259200)
        job, approval, root = self.spans(ctx)
        self.assertEqual(root.kind, SpanKind.SERVER)
        self.assertEqual(root.context.trace_id, int("a" * 32, 16))
        self.assertEqual(root.parent.span_id, int("b" * 16, 16))
        self.assertEqual(root.attributes["agent.info.code"], "ai-test")
        self.assertEqual(root.attributes["agent.session.executor"], "user")
        self.assertEqual(root.attributes["async_task.schedule_delay_ms"], 5000)
        self.assertEqual(root.attributes["async_task.upstream_trace_id"], "a" * 32)
        self.assertEqual(root.attributes["async_task.upstream_span_id"], "b" * 16)
        self.assertEqual(root.attributes["async_task.effective_duration_ms"], 10000)
        for span in (job, approval, root):
            self.assertEqual(span.attributes["async_task.finish_time_ms"], root.end_time // 10**6)
        self.assertEqual(root.attributes["execute_time"], 10)
        self.assertEqual(root.end_time - root.start_time, 259200 * 10**9)
        self.assertEqual(job.parent.span_id, root.context.span_id)
        self.assertEqual(approval.attributes["node.category"], "approval")
        self.assertNotIn("async_task.template_id", root.attributes)
        self.assertTrue(encode_spans([job, approval, root]).SerializeToString())

    def test_history_parallel_and_subprocess(self):
        self.task = self.create_task(
            "parallel",
            {
                "container": {"type": "SubProcess", "pipeline": {"activities": {"a": activity("script")}}},
                "b": activity("job"),
                "excluded": activity("agent_tool"),
                "skip": activity("other"),
            },
        )
        self.state("container", 0, 120, "parallel")
        self.state("a", 30, 90, "parallel", loop=2)
        self.state("b", 45, 100, "parallel", retry=1)
        self.state("excluded", 100, 120, "parallel")
        self.state("skip", 0, 120, "parallel", skip=True)
        for node, start, end in [("a", 0, 25), ("b", 30, 40)]:
            ExecutionHistory.objects.create(
                node_id=node,
                version="old",
                started_time=self.start + timedelta(seconds=start),
                archived_time=self.start + timedelta(seconds=end),
                inputs="secret",
                outputs="secret",
            )
        with self.assertNumQueries(4):
            spans = self.spans()
        self.assertEqual(len(spans), 8)
        self.assertEqual(spans[-1].attributes["execute_time"], 95)
        a = [s for s in spans[:-1] if s.attributes["node.id"] == "a"]
        self.assertEqual(len(a), 2)
        self.assertTrue(all(s.parent.span_id == spans[0].context.span_id for s in a))
        self.assertEqual(len({s.context.span_id for s in spans}), 8)
        self.assertNotIn(b"secret", encode_spans(spans).SerializeToString())

    def test_independent_child(self):
        self.task = self.create_task("parent", {"sub": activity("subprocess_plugin")})
        self.state("sub", 0, 100, "parent")
        child = self.create_task("child", {"pause": activity("pause_node"), "script": activity("job")}, True)
        TaskFlowRelation.objects.create(root_task_id=self.task.id, parent_task_id=self.task.id, task_id=child.id)
        TaskCallBackRecord.objects.create(
            task_id=child.id, url="", extra_info=json.dumps({"node_id": "sub", "node_version": "vsub"})
        )
        self.state("pause", 0, 75, "child")
        self.state("script", 75, 100, "child")
        sub, pause, script, root = self.spans()
        self.assertEqual(root.attributes["execute_time"], 25)
        self.assertEqual(script.parent.span_id, sub.context.span_id)
        self.assertEqual(pause.attributes["node.task_id"], child.id)
        self.assertEqual(pause.attributes["node.subprocess_depth"], 1)

    def test_child_callback_and_invalid_parent_count_one_gap(self):
        self.task = self.create_task("parent", {"sub": activity("subprocess_plugin")})
        sub = self.state("sub", 0, 90, "parent")
        child = self.create_task("child", {"script": activity("job")}, True)
        TaskFlowRelation.objects.create(root_task_id=self.task.id, parent_task_id=self.task.id, task_id=child.id)
        TaskCallBackRecord.objects.create(
            task_id=child.id, url="", extra_info=json.dumps({"node_id": "sub", "node_version": "vsub"})
        )
        self.state("script", 10, 20, "child")
        self.assertTrue(self.spans()[-1].attributes["async_task.data_complete"])
        State.objects.filter(pk=sub.pk).update(started_time=None)
        for missing in (False, True):
            with self.subTest(missing=missing):
                if missing:
                    sub.delete()
                root = self.spans()[-1].attributes
                self.assertEqual(root["async_task.missing_node_count"], 1)
                self.assertEqual(root["async_task.data_completeness"], "incomplete")
                self.assertEqual(root["execute_time"], 10)

    def test_distinct_missing_parents_are_not_merged(self):
        self.task = self.create_task("parent", {key: activity("subprocess_plugin") for key in ("a", "b")})
        for key in ("a", "b"):
            child = self.create_task("child" + key, {"job" + key: activity("job")}, True)
            TaskFlowRelation.objects.create(root_task_id=self.task.id, parent_task_id=self.task.id, task_id=child.id)
            TaskCallBackRecord.objects.create(
                task_id=child.id, url="", extra_info=json.dumps({"node_id": key, "node_version": "v" + key})
            )
            self.state("job" + key, 0, 10, "child" + key)
        self.assertEqual(self.spans()[-1].attributes["async_task.missing_node_count"], 2)

    def test_revoke(self):
        self.task.pipeline_instance.is_revoked = True
        self.state("job", 0, 10)
        root = self.spans()[-1]
        self.assertEqual(root.status.status_code, StatusCode.ERROR)
        self.assertEqual(root.attributes["execute_time"], 0)
        self.assertNotIn("agent.info.code", root.attributes)

    @patch("gcloud.analysis_statistics.tasks.report_execution_trace.apply_async")
    def test_no_template(self, enqueue):
        self.assertTrue(pipeline_archive_statistics_task("root"))
        enqueue.assert_called_once_with(
            args=[self.task.id],
            queue="task_execution_trace",
            routing_key="task_execution_trace",
            retry=False,
        )
        self.assertIsNotNone(TaskExecutionTrace.objects.get(task=self.task).next_attempt_at)

    @override_settings(TASK_EXECUTION_TRACE_ENABLED=False)
    def test_disabled(self):
        with self.assertNumQueries(0):
            capture(self.request, task=self.task)
            execution_trace.report(self.task)

    @override_settings(TASK_TRACE_ENDPOINT="http://localhost:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace, "BATCH_SIZE", 1)
    @patch.object(execution_trace, "TaskSpanExporter")
    def test_export_retry_and_duplicate(self, factory):
        self.state("job", 0, 10)
        capture(self.request, task=self.task)
        exporter = factory.return_value
        exporter.send_batch = Mock(side_effect=[execution_trace.CollectorUnavailable(), None, None])
        with self.assertRaises(RuntimeError):
            execution_trace.report(self.task)
        for _ in range(10):
            report_execution_trace(self.task.pk)
        self.assertEqual(factory.call_count, 1)
        self.assertEqual(TaskExecutionTrace.objects.get(task=self.task).failures, 1)
        self.retry_due()
        report_execution_trace(self.task.pk)
        report_execution_trace(self.task.pk)
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(exporter.send_batch.call_count, 3)
        first, retry, root = [call.args[0][0] for call in exporter.send_batch.call_args_list]
        self.assertEqual(first.context, retry.context)
        self.assertEqual(first.parent.span_id, root.context.span_id)
        self.assertTrue(TaskExecutionTrace.objects.get(task=self.task).reported_at)

    def start_request(self, success=True):
        options = start_options(self.request)
        with patch.object(TaskFlowInstance, "task_action", return_value={"result": success}) as start:
            prepare_and_start_task.apply(
                args=[self.task.pk, self.project.pk, "user", self.request.user.tenant_id], throw=True, **options
            )
            return start.called

    def test_start_does_not_replace_agent_with_gateway_or_bad_header(self):
        capture(self.request, task=self.task)
        self.request.app.bk_app_code = "api-client"
        self.request.META["HTTP_TRACEPARENT"] = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
        self.assertTrue(self.start_request())
        ctx = TaskExecutionTrace.objects.get(task=self.task).context
        self.assertEqual(ctx["trace_id"], "a" * 32)
        self.assertEqual(ctx["agent"], "ai-test")
        self.assertEqual(ctx["starter_app"], "api-client")

    def test_only_actual_starter_wins_without_traceparent(self):
        self.request.app.bk_app_code = "creator"
        capture(self.request, task=self.task)
        self.request.app.bk_app_code = "ai-winner"
        self.request.META.clear()
        self.start_request()
        self.request.app.bk_app_code = "ai-loser"
        self.request.META["HTTP_TRACEPARENT"] = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
        self.start_request(False)
        ctx = TaskExecutionTrace.objects.get(task=self.task).context
        self.assertEqual(ctx["agent"], "ai-winner")
        self.assertNotIn("upstream", ctx)
        self.assertFalse(self.spans(ctx)[-1].attributes["async_task.context_complete"])
        self.assertEqual(ctx["creator_app"], "creator")
        self.assertEqual(ctx["trace_id"], "a" * 32)
        self.assertEqual(ctx["starter_app"], "ai-winner")

    @override_settings(TASK_TRACE_AGENT_APPS={"v_mcp_test": "ai-ops"})
    def test_mcp_mapping_and_tenant(self):
        self.request.app.bk_app_code = "v_mcp_test"
        self.request.user.tenant_id = "another"
        self.assertFalse(self.start_request())
        self.assertFalse(TaskExecutionTrace.objects.exists())
        self.request.user.tenant_id = self.project.tenant_id
        self.assertTrue(self.start_request())
        ctx = TaskExecutionTrace.objects.get(task=self.task).context
        self.assertEqual(ctx["agent"], "ai-ops")
        self.assertEqual(ctx["start_source"], "mcp")
        self.assertEqual(ctx["trace_id"], "a" * 32)

    def test_missing_clocked_context_is_unknown(self):
        for source in ("web", "unknown"):
            task = self.create_task(source, {"n": activity("job")})
            clock = ClockedTask.objects.create(project_id=self.project.pk, template_id=1, plan_start_time=self.start)
            if source == "web":
                capture(clocked=clock)
            bind_clocked_task(clock, task)
            self.assertEqual(TaskExecutionTrace.objects.get(task=task).context["source"], source)

    @override_settings(TASK_TRACE_ENDPOINT="http://localhost:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace, "TaskSpanExporter")
    def test_recover_failed_clocked_binding(self, factory):
        clock = ClockedTask.objects.create(
            project_id=self.project.pk,
            task_id=self.task.pk,
            template_id=1,
            plan_start_time=self.start - timedelta(seconds=42),
        )
        TaskFlowInstance.objects.filter(pk=self.task.pk).update(create_method="clocked", create_info=str(clock.pk))
        capture(self.request, clocked=clock)
        with patch.object(TaskExecutionTrace, "save", side_effect=OperationalError("bind failed")):
            bind_clocked_task(clock, self.task)
        self.state("job", 0, 10)
        self.state("approval", 10, 20)
        report_execution_trace(self.task.pk)
        node, _, root = factory.return_value.send_batch.call_args.args[0]
        self.assertEqual(node.attributes["agent.info.code"], "ai-test")
        self.assertEqual(root.context.trace_id, int("a" * 32, 16))
        self.assertEqual(root.attributes["async_task.clocked_task_id"], clock.pk)
        self.assertEqual(root.attributes["async_task.schedule_delay_ms"], 42_000)
        self.assertEqual(root.attributes["async_task.create_source"], "api")
        self.assertTrue(root.attributes["async_task.context_complete"])
        self.assertEqual(TaskExecutionTrace.objects.get(task=self.task).context["agent"], "ai-test")

    def test_unverified_clocked_task_never_inherits_agent(self):
        self.task.create_method = "clocked"
        self.state("job", 0, 10)
        self.state("approval", 10, 20)
        for project, task in ((self.project.pk + 1, self.task.pk), (self.project.pk, self.task.pk + 1)):
            clock = ClockedTask.objects.create(
                project_id=project, task_id=task, template_id=1, plan_start_time=self.start
            )
            self.task.create_info = str(clock.pk)
            capture(self.request, clocked=clock)
            root = self.spans()[-1]
            self.assertNotIn("agent.info.code", root.attributes)
            self.assertFalse(root.attributes["async_task.context_complete"])
            self.assertFalse(root.attributes["async_task.data_complete"])
            self.assertEqual(root.attributes["async_task.create_source"], "unknown")

    def test_partial_state_and_unvisited_branch_are_uncertain(self):
        self.task = self.create_task("two", {"a": activity("job"), "b": activity("job")})
        self.state("a", 0, 10, "two")
        b = self.state("b", 10, 21, "two")
        complete = self.spans()[-1]
        self.assertEqual(complete.attributes["execute_time"], 21)
        self.assertEqual(complete.attributes["async_task.data_completeness"], "complete")
        b.delete()
        root = self.spans()[-1]
        self.assertFalse(root.attributes["async_task.data_complete"])
        self.assertEqual(root.attributes["async_task.data_completeness"], "unknown")
        self.assertEqual(root.attributes["async_task.missing_node_count"], 0)
        self.assertEqual(root.attributes["async_task.unknown_node_count"], 1)
        self.assertEqual(root.attributes["execute_time"], 10)

    def add_history(self, start, end, loop=1, retry=0):
        return ExecutionHistory.objects.create(
            node_id="job",
            version=f"old-{loop}-{retry}",
            loop=loop,
            retry=retry,
            started_time=self.start + timedelta(seconds=start),
            archived_time=self.start + timedelta(seconds=end),
            inputs="",
            outputs="",
        )

    def test_retry_history_gap_preserves_only_known_time(self):
        self.state("approval", 21, 30)
        self.state("job", 11, 21, retry=1)
        old = self.add_history(0, 8)
        full = self.spans()[-1].attributes
        self.assertEqual(full["execute_time"], 18)
        self.assertTrue(full["async_task.data_complete"])
        old.delete()
        with self.assertNumQueries(4):
            root = self.spans()[-1].attributes
        self.assertEqual(root["execute_time"], 10)
        self.assertEqual(root["async_task.missing_node_count"], 1)
        self.assertEqual(root["async_task.data_completeness"], "incomplete")
        self.assertFalse(root["async_task.data_complete"])

    def test_history_without_current_state_is_incomplete(self):
        self.state("approval", 21, 30)
        self.add_history(0, 8)
        job, _, root = self.spans()
        self.assertEqual(job.attributes["node.status"], "UNKNOWN")
        self.assertEqual(root.attributes["execute_time"], 8)
        self.assertFalse(root.attributes["async_task.data_complete"])
        self.assertEqual(root.attributes["async_task.missing_node_count"], 1)

    def test_missing_retry_in_previous_loop_and_missing_loop(self):
        self.state("approval", 21, 30)
        self.add_history(0, 2)
        middle = self.add_history(3, 5, retry=1)
        self.add_history(6, 8, retry=2)
        second = self.add_history(9, 11, loop=2)
        self.state("job", 12, 21, loop=3)
        self.assertTrue(self.spans()[-1].attributes["async_task.data_complete"])
        middle.delete()
        self.assertFalse(self.spans()[-1].attributes["async_task.data_complete"])
        self.add_history(3, 5, retry=1)
        second.delete()
        self.assertFalse(self.spans()[-1].attributes["async_task.data_complete"])

    def test_v1_retry_count_accumulates_across_loops(self):
        from pipeline.engine.models import History, Status

        self.task = self.create_task("legacy", {"job": activity("job")})
        self.task.engine_ver = 1
        Status.objects.create(
            id="job",
            state="FINISHED",
            loop=2,
            retry=1,
            started_time=self.start + timedelta(seconds=8),
            archived_time=self.start + timedelta(seconds=12),
        )
        for i in (0, 4):
            History.objects.create(
                identifier="job",
                loop=1,
                started_time=self.start + timedelta(seconds=i),
                archived_time=self.start + timedelta(seconds=i + 3),
            )
        self.assertTrue(self.spans()[-1].attributes["async_task.data_complete"])
        History.objects.filter(identifier="job", started_time=self.start).delete()
        self.assertFalse(self.spans()[-1].attributes["async_task.data_complete"])

    def test_skipped_attempt_does_not_replace_missing_retry(self):
        self.state("approval", 21, 30)
        self.state("job", 11, 21, retry=1, skip=True)
        first = self.add_history(0, 8)
        self.add_history(11, 16, retry=1)
        full = self.spans()[-1].attributes
        self.assertTrue(full["async_task.data_complete"])
        self.assertEqual(full["execute_time"], 13)
        first.delete()
        self.assertFalse(self.spans()[-1].attributes["async_task.data_complete"])

    def test_skip_marker_requires_last_failed_attempt(self):
        self.state("approval", 21, 30)
        self.state("job", 11, 21, retry=1, skip=True)
        self.add_history(0, 8)
        last = self.add_history(11, 16, retry=1)
        self.assertEqual(self.spans()[-1].attributes["execute_time"], 13)
        last.delete()
        root = self.spans()[-1].attributes
        self.assertEqual(root["execute_time"], 8)
        self.assertEqual(root["async_task.data_completeness"], "incomplete")
        self.assertEqual(root["async_task.missing_node_count"], 1)

    def test_skipped_previous_loop_requires_failure_in_that_loop(self):
        self.state("approval", 31, 40)
        first = self.add_history(0, 8)
        skipped = self.add_history(0, 15)
        skipped.skip = True
        skipped.save()
        self.state("job", 20, 30, loop=2)
        self.assertTrue(self.spans()[-1].attributes["async_task.data_complete"])
        first.delete()
        self.assertEqual(self.spans()[-1].attributes["async_task.data_completeness"], "incomplete")

    def test_v1_skip_requires_failure_before_skip(self):
        from pipeline.engine.models import History, Status

        self.task = self.create_task("legacy", {"job": activity("job")})
        self.task.engine_ver = 1
        end = self.start + timedelta(seconds=12)
        Status.objects.create(id="job", state="FINISHED", started_time=end, archived_time=end, skip=True)
        failed = History.objects.create(
            identifier="job", started_time=self.start, archived_time=self.start + timedelta(seconds=8)
        )
        self.assertTrue(self.spans()[-1].attributes["async_task.data_complete"])
        failed.delete()
        self.assertEqual(self.spans()[-1].attributes["async_task.missing_node_count"], 1)

    def test_invalid_current_and_history_gap_count_one_missing_node(self):
        self.task = self.create_task("invalid", {"job": activity("job")})
        current = self.state("job", 11, 21, "invalid", retry=1)
        State.objects.filter(pk=current.pk).update(started_time=None)
        old = self.add_history(0, 8)
        for remaining in (8, 0):
            root = self.spans()[-1].attributes
            self.assertEqual(root["execute_time"], remaining)
            self.assertEqual(root["async_task.missing_node_count"], 1)
            self.assertEqual(root["async_task.data_completeness"], "incomplete")
            if remaining:
                old.delete()

    def test_missing_child_relation_and_skipped_call(self):
        self.task = self.create_task("parent", {"sub": activity("subprocess_plugin")})
        state = self.state("sub", 0, 100, "parent")
        root = self.spans()[-1]
        self.assertEqual(root.attributes["async_task.missing_child_count"], 1)
        self.assertFalse(root.attributes["async_task.data_complete"])
        self.assertEqual(root.attributes["async_task.data_completeness"], "incomplete")
        State.objects.filter(pk=state.pk).update(skip=True)
        # 跳过不要求有成功的子任务，但必须有跳过前的失败记录。
        self.assertEqual(self.spans()[-1].attributes["async_task.missing_child_count"], 0)
        self.assertFalse(self.spans()[-1].attributes["async_task.data_complete"])
        ExecutionHistory.objects.create(
            node_id="sub",
            version="failed",
            started_time=self.start,
            archived_time=self.start + timedelta(seconds=5),
            inputs="",
            outputs="",
        )
        self.assertTrue(self.spans()[-1].attributes["async_task.data_complete"])

    def test_configured_custom_manual(self):
        EnvironmentVariables.objects.create(key="MANUAL_WAITING_COMPONENT_CODES", value=" custom_approval , other ")
        self.task = self.create_task("custom", {"custom": activity("custom_approval")})
        self.state("custom", 0, 100, "custom")
        node, root = self.spans()
        self.assertTrue(node.attributes["node.is_human_interaction"])
        self.assertEqual(root.attributes["execute_time"], 0)

    def test_missing_child_snapshot_and_record_do_not_drop_healthy_spans(self):
        self.state("job", 0, 17)
        child = self.create_task("missing", {"child": activity("job")}, True)
        for task_id in (child.id, 9999):
            TaskFlowRelation.objects.create(root_task_id=self.task.id, parent_task_id=self.task.id, task_id=task_id)
        PipelineInstance.objects.filter(pk=child.pipeline_instance_id).update(execution_snapshot=None, is_expired=True)
        node, root = self.spans()
        self.assertEqual(node.attributes["node.id"], "job")
        self.assertEqual(root.attributes["execute_time"], 17)
        self.assertFalse(root.attributes["async_task.data_complete"])
        self.assertEqual(root.attributes["async_task.missing_child_count"], 2)

    def test_missing_child_states_and_invalid_callback(self):
        child = self.create_task("missing", {"child": activity("job")}, True)
        TaskFlowRelation.objects.create(root_task_id=self.task.id, parent_task_id=self.task.id, task_id=child.id)
        TaskCallBackRecord.objects.create(task_id=child.id, url="", extra_info="bad")
        self.state("job", 0, 7)
        self.assertEqual(self.spans()[-1].attributes["async_task.missing_child_count"], 1)
        self.state("child", 7, 10, "missing")
        root = self.spans()[-1]
        self.assertEqual(root.attributes["async_task.missing_node_count"], 1)
        self.assertEqual(root.attributes["execute_time"], 10)

    def test_subprocess_reentry_index(self):
        self.task = self.create_task(
            "nested", {"p": {"type": "SubProcess", "pipeline": {"activities": {"a": activity("job")}}}}
        )
        for node in ("p", "a"):
            self.state(node, 10, 15, "nested", loop=2)
            ExecutionHistory.objects.create(
                node_id=node,
                version="old",
                started_time=self.start,
                archived_time=self.start + timedelta(seconds=5),
                inputs="",
                outputs="",
            )
        parent1, parent2, a1, a2, root = self.spans()
        self.assertEqual(a1.parent.span_id, parent1.context.span_id)
        self.assertEqual(a2.parent.span_id, parent2.context.span_id)
        self.assertEqual(root.attributes["execute_time"], 10)
        self.assertTrue(root.attributes["async_task.data_complete"])

    @patch.object(tasks.report_execution_trace, "apply_async")
    def test_outbox_handles_publish_failure_and_deduplicates(self, enqueue):
        enqueue.side_effect = [RuntimeError("no broker"), None]
        pipeline_archive_statistics_task("root")
        pending = TaskExecutionTrace.objects.get(task=self.task)
        self.assertIsNotNone(pending.next_attempt_at)
        TaskExecutionTrace.objects.filter(pk=pending.pk).update(next_attempt_at=self.start - timedelta(seconds=1))
        tasks.sweep_execution_traces()
        tasks.sweep_execution_traces()
        pipeline_archive_statistics_task("root")
        self.assertEqual(enqueue.call_count, 2)

    @patch.object(tasks.pipeline_archive_statistics_task, "delay", side_effect=RuntimeError("offline"))
    def test_archive_publish_failure(self, enqueue):
        from gcloud.analysis_statistics.signals.handlers import pipeline_instance_finish_handler

        pipeline_instance_finish_handler(PipelineInstance, "root")
        self.assertLessEqual(TaskExecutionTrace.objects.get(task=self.task).next_attempt_at, timezone.now())

    @patch.object(tasks.pipeline_archive_statistics_task, "delay")
    @patch.object(tasks.report_execution_trace, "apply_async")
    def test_unconsumed_archive_and_failed_archive_write_are_recoverable(self, publish, archive):
        from gcloud.analysis_statistics.signals import handlers

        capture(self.request, task=self.task)
        handlers.pipeline_instance_finish_handler(PipelineInstance, "root")
        archive.assert_called_once_with(instance_id="root")
        tasks.sweep_execution_traces()
        publish.assert_called_once()
        handlers.pipeline_instance_revoke_handler(PipelineInstance, "root")
        tasks.sweep_execution_traces()
        publish.assert_called_once()

        task = self.create_task("revoked", {"a": activity("job")})
        handlers.pipeline_instance_revoke_handler(PipelineInstance, "revoked")
        with patch.object(TaskExecutionTrace.objects, "get_or_create", side_effect=OperationalError("db error")):
            self.assertTrue(pipeline_archive_statistics_task("revoked"))
        tasks.sweep_execution_traces()
        self.assertEqual(publish.call_count, 2)
        self.assertEqual(publish.call_args.kwargs["args"], [task.pk])

    @patch.object(tasks.pipeline_archive_statistics_task, "delay")
    @patch.object(tasks.report_execution_trace, "apply_async")
    def test_archive_recovers_signal_database_error(self, publish, archive):
        from gcloud.analysis_statistics.signals import handlers

        with patch.object(handlers, "mark_trace_pending", side_effect=OperationalError("signal failed")):
            handlers.pipeline_instance_finish_handler(PipelineInstance, "root")
        archive.assert_called_once()
        pipeline_archive_statistics_task("root")
        publish.assert_called_once()

    @patch.object(tasks.pipeline_archive_statistics_task, "delay")
    def test_signal_queries_independent_of_node_count(self, archive):
        from gcloud.analysis_statistics.signals import handlers

        with self.settings(TASK_EXECUTION_TRACE_ENABLED=False), self.assertNumQueries(0):
            handlers.pipeline_instance_finish_handler(PipelineInstance, "root")
        capture(self.request, task=self.task)
        # 保存点、查询任务、按唯一键更新、释放保存点。无快照和节点查询。
        with self.assertNumQueries(4):
            handlers.pipeline_instance_finish_handler(PipelineInstance, "root")

    def test_large_snapshot_reads_only_two_history_batches(self):
        self.task = self.create_task("large", {str(i): activity("job") for i in range(501)})
        self.state("500", 0, 10, "large")
        with self.assertNumQueries(5):
            spans = self.spans()
        self.assertEqual(spans[-1].attributes["execute_time"], 10)
        self.assertEqual(spans[-1].attributes["async_task.node_count"], 1)

    def test_legacy_engine(self):
        from pipeline.engine.models import Status

        self.task.engine_ver = 1
        Status.objects.create(
            id="job", state="FINISHED", started_time=self.start, archived_time=self.start + timedelta(seconds=10)
        )
        self.assertEqual(self.spans()[-1].attributes["execute_time"], 10)

    @override_settings(TASK_TRACE_ENDPOINT="http://localhost:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_OTEL_BK_DATA_ID": "1"}, clear=True)
    @patch.object(execution_trace, "TaskSpanExporter")
    def test_dedicated_endpoint_requires_own_data_id(self, factory):
        with self.assertRaisesRegex(ValueError, "BKAPP_TASK_TRACE_DATA_ID"):
            execution_trace.report(self.task)
        factory.assert_not_called()
        record = TaskExecutionTrace.objects.get(task=self.task)
        self.assertIsNone(record.reported_at)
        self.assertIsNone(record.lease_until)

    def test_real_otlp_export_to_local_receiver(self):
        self.check_receiver(False)

    def test_real_partial_rejection_is_retried(self):
        self.check_receiver(True)

    def check_receiver(self, reject):
        from concurrent.futures import ThreadPoolExecutor

        import grpc
        from opentelemetry.proto.collector.trace.v1 import trace_service_pb2, trace_service_pb2_grpc

        received = []

        class Collector(trace_service_pb2_grpc.TraceServiceServicer):
            def Export(self, request, context):
                received.extend(request.resource_spans[0].scope_spans[0].spans)
                if reject and len(received) == 2:
                    return trace_service_pb2.ExportTraceServiceResponse(
                        partial_success=trace_service_pb2.ExportTracePartialSuccess(rejected_spans=1)
                    )
                return trace_service_pb2.ExportTraceServiceResponse()

        self.state("job", 0, 27)
        capture(self.request, task=self.task)
        with ThreadPoolExecutor(max_workers=1) as pool:
            server = grpc.server(pool)
            trace_service_pb2_grpc.add_TraceServiceServicer_to_server(Collector(), server)
            port = server.add_insecure_port("127.0.0.1:0")
            server.start()
            try:
                with self.settings(TASK_TRACE_ENDPOINT=f"http://127.0.0.1:{port}"), patch.dict(
                    "os.environ", {"BKAPP_TASK_TRACE_TOKEN": "local-dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"}, clear=True
                ):
                    if reject:
                        with self.assertRaisesRegex(execution_trace.CollectorUnavailable, "rejected 1"):
                            report_execution_trace(self.task.id)
                        pending = TaskExecutionTrace.objects.get(task=self.task)
                        self.assertIsNone(pending.reported_at)
                        self.assertIsNotNone(pending.next_attempt_at)
                        self.retry_due()
                    report_execution_trace(self.task.id)
                    if reject:
                        self.assertEqual([s.span_id for s in received[:2]], [s.span_id for s in received[2:]])
                        del received[:2]
            finally:
                server.stop(grace=0).wait()
        self.assertEqual([s.name for s in received], ["async_task.node.execution", "async_task.execution"])
        self.assertEqual(received[0].parent_span_id, received[1].span_id)
        self.assertEqual(received[1].trace_id, bytes.fromhex("a" * 32))
        self.assertEqual(received[1].parent_span_id, bytes.fromhex("b" * 16))
        self.assertEqual({a.key: a.value.int_value for a in received[1].attributes}["execute_time"], 27)

    @override_settings(TASK_TRACE_ENDPOINT="http://localhost:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace, "BATCH_SIZE", 1)
    @patch.object(execution_trace, "TaskSpanExporter")
    @patch.object(execution_trace, "RENEW_SECONDS", 0)
    def test_resume_confirmed_batches_and_renew_lease(self, factory):
        self.state("job", 0, 10)
        sent = []

        def send(batch, timeout):
            rec = TaskExecutionTrace.objects.get(task=self.task)
            sent.append((batch[0].context.span_id, rec.lease_until, rec.sent_batches))
            self.assertLessEqual(timeout, 5)
            if len(sent) == 2:
                raise execution_trace.CollectorUnavailable("failed")

        factory.return_value.send_batch.side_effect = send
        with self.assertRaises(execution_trace.CollectorUnavailable):
            report_execution_trace(self.task.pk)
        self.retry_due()
        report_execution_trace(self.task.pk)
        self.assertEqual([row[2] for row in sent], [0, 1, 1])
        self.assertGreater(sent[1][1], sent[0][1])
        self.assertEqual(sent[1][0], sent[2][0])
        rec = TaskExecutionTrace.objects.get(task=self.task)
        self.assertIsNotNone(rec.reported_at)
        self.assertIsNone(rec.next_attempt_at)

    @override_settings(TASK_TRACE_ENDPOINT="http://localhost:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace, "BATCH_SIZE", 1)
    @patch.object(execution_trace, "TaskSpanExporter")
    def test_resume_keeps_manual_and_agent_policy(self, factory):
        self.task = self.create_task("policy", {"job": activity("job"), "agent": activity("agent_tool")})
        self.state("job", 0, 23, "policy")
        self.state("agent", 23, 50, "policy")
        send = factory.return_value.send_batch
        send.side_effect = [None, None, execution_trace.CollectorUnavailable("retry"), None]
        with self.assertRaises(execution_trace.CollectorUnavailable):
            report_execution_trace(self.task.pk)
        EnvironmentVariables.objects.create(key="MANUAL_WAITING_COMPONENT_CODES", value="job")
        self.retry_due()
        with self.settings(TASK_TRACE_AGENT_PLUGINS=set()), patch(
            "gcloud.analysis_statistics.service._get_excluded_component_codes", side_effect=AssertionError
        ):
            report_execution_trace(self.task.pk)
        job, agent, failed, root = [call.args[0][0] for call in send.call_args_list]
        self.assertEqual(job.attributes["node.category"], "automation")
        self.assertEqual(agent.attributes["node.category"], "agent")
        self.assertEqual(failed.attributes["execute_time"], 23)
        self.assertEqual(root.attributes["execute_time"], 23)
        self.assertIsNotNone(TaskExecutionTrace.objects.get(task=self.task).reported_at)

    @override_settings(TASK_TRACE_ENDPOINT="http://localhost:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace, "BATCH_SIZE", 1)
    @patch.object(execution_trace, "TaskSpanExporter")
    def test_changed_execution_interval_invalidates_confirmed_prefix(self, factory):
        state = self.state("job", 0, 23)
        send = factory.return_value.send_batch
        send.side_effect = [None, execution_trace.CollectorUnavailable("retry"), None, None]
        with self.assertRaises(execution_trace.CollectorUnavailable):
            report_execution_trace(self.task.pk)
        State.objects.filter(pk=state.pk).update(archived_time=self.start + timedelta(seconds=30))
        self.retry_due()
        with self.assertRaisesRegex(RuntimeError, "batch content changed"):
            report_execution_trace(self.task.pk)
        self.assertEqual(TaskExecutionTrace.objects.get(task=self.task).sent_batches, 0)
        self.assertEqual(send.call_count, 2)
        self.retry_due()
        report_execution_trace(self.task.pk)
        self.assertEqual(send.call_count, 4)
        self.assertEqual(send.call_args.args[0][0].attributes["execute_time"], 30)

    @patch.object(execution_trace, "export_task", side_effect=execution_trace.CollectorUnavailable("busy"))
    def test_circuit_stops_worker_queries_and_recovers(self, send):
        for _ in range(3):
            with self.assertRaises(execution_trace.CollectorUnavailable):
                report_execution_trace(self.task.pk)
            self.retry_due()
        with self.assertNumQueries(0):
            report_execution_trace(self.task.pk)
            tasks.sweep_execution_traces()
        self.assertEqual(send.call_count, 3)
        with patch.object(execution_trace.time, "monotonic", return_value=execution_trace.breaker.until + 1):
            self.assertFalse(execution_trace.breaker.is_open())
            send.side_effect = None
            report_execution_trace(self.task.pk)
        self.assertEqual(send.call_count, 4)
        self.assertEqual(execution_trace.breaker.failures, 0)

    @override_settings(TASK_TRACE_ENDPOINT="http://localhost:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace.TaskSpanExporter, "_stub")
    def test_outage_has_no_sdk_sleep(self, stub):
        import grpc

        class Busy(grpc.RpcError):
            def code(self):
                return grpc.StatusCode.UNAVAILABLE

        stub.return_value.Export.side_effect = Busy()
        with self.assertRaises(execution_trace.CollectorUnavailable):
            report_execution_trace(self.task.pk)
        stub.return_value.Export.assert_called_once()
        pending = TaskExecutionTrace.objects.get(task=self.task)
        self.assertIsNone(pending.lease_until)
        self.assertIsNotNone(pending.next_attempt_at)

    @override_settings(TASK_TRACE_ENDPOINT="http://localhost:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace, "EXPORT_SECONDS", 0)
    @patch.object(execution_trace, "TaskSpanExporter")
    def test_timeout_releases_lease(self, factory):
        with self.assertRaises(TimeoutError):
            report_execution_trace(self.task.pk)
        factory.return_value.send_batch.assert_not_called()
        self.assertIsNone(TaskExecutionTrace.objects.get(task=self.task).lease_until)

    @override_settings(TASK_TRACE_ENDPOINT="http://127.0.0.1:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace, "TaskSpanExporter")
    def test_slow_collection_renews_before_first_send_and_has_separate_budget(self, factory):
        from gcloud.analysis_statistics import execution_nodes

        self.task = self.create_task("large", {str(i): activity("job") for i in range(501)})
        self.state("0", 0, 10, "large")
        now = timezone.now()
        offset = 0
        windows = []
        original = execution_nodes.batches

        def slow_batches(keys):
            nonlocal offset
            for ids in original(keys):
                if len(ids) == 500:
                    windows.append(TaskExecutionTrace.objects.get(task=self.task).lease_until)
                    offset += 121
                    tasks.sweep_execution_traces()
                elif ids == ["500"]:
                    windows.append(TaskExecutionTrace.objects.get(task=self.task).lease_until)
                yield ids

        with patch.object(execution_nodes, "batches", side_effect=slow_batches), patch.object(
            timezone, "now", side_effect=lambda: now + timedelta(seconds=offset)
        ), patch.object(execution_trace.time, "monotonic", side_effect=lambda: offset), patch.object(
            tasks, "_publish_trace"
        ) as publish:
            report_execution_trace(self.task.pk)
        publish.assert_not_called()
        self.assertGreater(windows[1], windows[0])
        factory.return_value.send_batch.assert_called_once()
        self.assertTrue(TaskExecutionTrace.objects.get(task=self.task).reported_at)

    @patch.object(execution_trace, "TaskSpanExporter")
    @override_settings(TASK_TRACE_ENDPOINT="http://127.0.0.1:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    def test_lease_lost_during_collection_cannot_send(self, factory):
        replacement = timezone.now() + timedelta(minutes=10)
        collect = execution_trace.collect_attempts

        def takeover(*args, **kwargs):
            yield from collect(*args, **kwargs)
            TaskExecutionTrace.objects.filter(task=self.task).update(
                lease_until=replacement, next_attempt_at=replacement
            )

        with patch.object(execution_trace, "collect_attempts", side_effect=takeover):
            with self.assertRaisesRegex(RuntimeError, "Lost task trace lease"):
                report_execution_trace(self.task.pk)
        factory.return_value.send_batch.assert_not_called()
        row = TaskExecutionTrace.objects.get(task=self.task)
        self.assertEqual(row.lease_until, replacement)
        self.assertIsNone(row.reported_at)
        self.assertEqual(row.failures, 0)

    @patch.object(execution_trace, "COLLECT_SECONDS", 1)
    @patch.object(execution_trace, "export_task")
    def test_collection_timeout_releases_lease_without_sending(self, send):
        elapsed = 0
        collect = execution_trace.collect_attempts

        def slow(*args, **kwargs):
            nonlocal elapsed
            yield from collect(*args, **kwargs)
            elapsed = 2

        with patch.object(execution_trace.time, "monotonic", side_effect=lambda: elapsed), patch.object(
            execution_trace, "collect_attempts", side_effect=slow
        ):
            with self.assertRaisesRegex(TimeoutError, "collection budget"):
                report_execution_trace(self.task.pk)
        send.assert_not_called()
        row = TaskExecutionTrace.objects.get(task=self.task)
        self.assertIsNone(row.lease_until)
        self.assertIsNotNone(row.retry_after)
        self.assertEqual(row.failures, 1)

    @patch.object(tasks.report_execution_trace, "apply_async")
    def test_busy_worker_keeps_export_pending_for_beat(self, publish):
        tasks.mark_trace_pending(self.task)
        publish.assert_called_once()
        with tasks._trace_slots, tasks._trace_slots, self.assertNumQueries(1):
            report_execution_trace.apply(args=[self.task.pk], throw=True)
        record = TaskExecutionTrace.objects.get(task=self.task)
        self.assertLessEqual(record.next_attempt_at, timezone.now() + timedelta(seconds=90))
        self.assertGreater(record.next_attempt_at, timezone.now() + timedelta(seconds=25))
        self.assertEqual(record.failures, 0)
        self.assertIsNone(record.lease_until)
        record.next_attempt_at = self.start
        record.save()
        tasks.sweep_execution_traces()
        self.assertEqual(publish.call_count, 2)

    def test_busy_worker_does_not_shorten_failure_backoff(self):
        later = timezone.now() + timedelta(minutes=15)
        row = TaskExecutionTrace.objects.create(task=self.task, next_attempt_at=later, retry_after=later, failures=4)
        with tasks._trace_slots, tasks._trace_slots:
            report_execution_trace.apply(args=[self.task.pk], throw=True)
        row.refresh_from_db()
        self.assertEqual(row.next_attempt_at, later)

    def test_manual_replay_during_outage_does_not_acknowledge_success(self):
        row = TaskExecutionTrace.objects.create(task=self.task, failures=execution_trace.MAX_FAILURES)
        with patch.object(execution_trace.breaker, "is_open", return_value=True), patch.object(
            report_execution_trace, "retry", side_effect=Retry()
        ) as retry, self.assertRaises(Retry):
            report_execution_trace.apply(args=[self.task.pk], kwargs={"force": True}, throw=True)
        retry.assert_called_once_with(countdown=60)
        with patch.object(execution_trace.breaker, "is_open", side_effect=[False, True]), self.assertRaises(
            execution_trace.CollectorUnavailable
        ):
            report_execution_trace(self.task.pk, force=True)
        row.refresh_from_db()
        self.assertIsNone(row.reported_at)
        self.assertEqual(row.failures, execution_trace.MAX_FAILURES)

    def test_busy_worker_retries_forced_replay_outside_beat_limit(self):
        with tasks._trace_slots, tasks._trace_slots, patch.object(
            report_execution_trace, "retry", side_effect=Retry()
        ) as retry, self.assertRaises(Retry):
            report_execution_trace.apply(args=[self.task.pk], kwargs={"force": True}, throw=True)
        retry.assert_called_once_with(countdown=30)

    @patch.object(execution_trace, "export_task")
    def test_crashed_worker_lease_expires(self, send):
        record = TaskExecutionTrace.objects.create(task=self.task, lease_until=timezone.now() + timedelta(minutes=1))
        report_execution_trace(self.task.pk)
        send.assert_not_called()
        record.lease_until = timezone.now() - timedelta(minutes=1)
        record.save()
        report_execution_trace(self.task.pk)
        send.assert_called_once()

    def test_beat_schedule_can_be_enabled_and_disabled(self):
        from celery import Celery
        from django.conf import settings
        from django_celery_beat.schedulers import ModelEntry

        app = Celery("trace-test", broker="memory://", set_as_current=False)
        self.addCleanup(app.close)
        for enabled in (True, False):
            name = "sweep_execution_traces"
            entry = ModelEntry.from_entry(name, app=app, **dict(settings.CELERYBEAT_SCHEDULE[name], enabled=enabled))
            self.assertEqual(entry.model.enabled, enabled)
            self.assertEqual(entry.model.queue, "task_execution_trace")
            self.assertEqual(entry.model.expire_seconds, 30)
            self.assertEqual(entry.task, tasks.sweep_execution_traces.name)

    @override_settings(TASK_EXECUTION_TRACE_ENABLED=False)
    def test_disabled_keeps_original_onetime_archive(self):
        with patch.object(
            tasks.TaskCommandDispatcher, "get_task_status", return_value={"result": False}
        ) as get_status, patch.object(tasks.report_execution_trace, "apply_async") as enqueue:
            self.assertFalse(pipeline_archive_statistics_task("root"))
        get_status.assert_called_once()
        enqueue.assert_not_called()
        self.assertFalse(TaskExecutionTrace.objects.exists())

    @patch.object(execution_trace, "export_task", side_effect=ValueError("invalid"))
    def test_retries_stop_at_limit(self, send):
        TaskExecutionTrace.objects.create(task=self.task, failures=execution_trace.MAX_FAILURES - 1)
        with self.assertRaises(ValueError):
            report_execution_trace(self.task.pk)
        with patch.object(tasks.report_execution_trace, "apply_async") as publish:
            tasks.mark_trace_pending(self.task)
            tasks.sweep_execution_traces()
            publish.assert_not_called()
        record = TaskExecutionTrace.objects.get(task=self.task)
        self.assertIsNone(record.reported_at)
        self.assertIsNone(record.next_attempt_at)
        self.assertEqual(record.failures, execution_trace.MAX_FAILURES)
        for _ in range(10):
            report_execution_trace(self.task.pk)
        send.assert_called_once()
        send.side_effect = None
        report_execution_trace(self.task.pk, force=True)
        report_execution_trace(self.task.pk, force=True)
        self.assertEqual(send.call_count, 2)
        record.refresh_from_db()
        self.assertIsNotNone(record.reported_at)

    @patch.object(execution_trace, "export_task")
    def test_force_replay_respects_active_lease(self, send):
        TaskExecutionTrace.objects.create(
            task=self.task, failures=execution_trace.MAX_FAILURES, lease_until=timezone.now() + timedelta(minutes=1)
        )
        report_execution_trace(self.task.pk, force=True)
        send.assert_not_called()

    @patch.object(execution_trace, "export_task")
    def test_fast_archive_waits_for_confirmed_starter(self, send):
        from gcloud.analysis_statistics.trace_context import mark_starting, record_start

        self.task.pipeline_instance.is_started = False
        mark_starting(self.task)
        tasks.mark_trace_pending(self.task, publish=False)
        execution_trace.report(self.task)
        send.assert_not_called()
        record_start(self.task, start_options(self.request)["headers"]["sops_start_context"])
        execution_trace.report(self.task)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1].context["agent"], "ai-test")

    @override_settings(TASK_TRACE_ENDPOINT="http://127.0.0.1:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace, "TaskSpanExporter")
    def test_late_starter_commits_while_export_loads_policy(self, factory):
        from gcloud.analysis_statistics.trace_context import record_start

        self.state("job", 0, 10)
        self.state("approval", 10, 20)
        self.request.app.bk_app_code = "creator"
        capture(self.request, task=self.task)
        TaskExecutionTrace.objects.filter(task=self.task).update(starting_until=timezone.now() - timedelta(seconds=1))
        self.request.app.bk_app_code = "ai-winner"
        self.request.META["HTTP_TRACEPARENT"] = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
        starter = start_options(self.request)["headers"]["sops_start_context"]
        policy = execution_trace.classification_policy()

        def confirm_before_freeze():
            # 确定性模拟导出读到旧上下文后，启动 Worker 提交成功归属。
            record_start(self.task, starter)
            return policy

        with patch.object(execution_trace, "classification_policy", side_effect=confirm_before_freeze):
            report_execution_trace(self.task.pk)
        record = TaskExecutionTrace.objects.get(task=self.task)
        self.assertEqual(record.context.get("agent"), "ai-winner")
        self.assertEqual(record.context["creator_app"], "creator")
        self.assertEqual(record.context["classification"], policy)
        self.assertIsNone(record.starting_until)
        self.assertIsNotNone(record.reported_at)
        job, _, root = factory.return_value.send_batch.call_args.args[0]
        self.assertEqual(job.attributes["agent.info.code"], "ai-winner")
        self.assertEqual(root.attributes["async_task.starter_app"], "ai-winner")
        self.assertEqual(root.context.trace_id, int("1" * 32, 16))
        self.assertEqual(root.parent.span_id, int("2" * 16, 16))
        self.assertTrue(root.attributes["async_task.data_complete"])

    @patch.object(execution_trace, "export_task")
    def test_all_start_markers_fail_then_beat_uses_confirmed_starter(self, send):
        from gcloud.analysis_statistics.trace_context import mark_starting, record_start

        capture(self.request, task=self.task)
        self.request.app.bk_app_code = "ai-real"
        self.task.pipeline_instance.is_started = False
        with patch.object(TaskExecutionTrace.objects, "filter", side_effect=OperationalError("busy")), patch.object(
            TaskExecutionTrace.objects, "select_for_update", side_effect=OperationalError("busy")
        ):
            starter = start_options(self.request, task_id=self.task.pk)["headers"]["sops_start_context"]
            mark_starting(self.task, starter)
        self.assertIsNone(TaskExecutionTrace.objects.get(task=self.task).starting_until)
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(
            start_time=timezone.now() - timedelta(seconds=1), finish_time=timezone.now()
        )
        report_execution_trace(self.task.pk)
        send.assert_not_called()
        waiting = TaskExecutionTrace.objects.get(task=self.task)
        self.assertIsNone(waiting.lease_until)
        self.assertIsNone(waiting.reported_at)
        self.assertEqual(waiting.failures, 0)
        self.assertGreater(waiting.next_attempt_at, timezone.now())
        record_start(self.task, starter)
        with patch.object(timezone, "now", return_value=waiting.next_attempt_at + timedelta(seconds=1)), patch.object(
            tasks, "_publish_trace", side_effect=report_execution_trace.run
        ):
            tasks.sweep_execution_traces()
        report_execution_trace(self.task.pk, force=True)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1].context["agent"], "ai-real")
        self.assertEqual(send.call_args.args[1].context["creator_app"], "ai-test")

    @patch.object(execution_trace, "export_task")
    def test_missing_start_marker_times_out_once_for_mcp(self, send):
        self.start = timezone.now() - timedelta(seconds=20)
        self.state("job", 0, 10)
        self.state("approval", 10, 20)
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(
            start_time=self.start, finish_time=timezone.now()
        )
        TaskFlowInstance.objects.filter(pk=self.task.pk).update(create_method="mcp")
        self.task.refresh_from_db()
        TaskExecutionTrace.objects.create(
            task=self.task, context={"source": "mcp", "caller": "creator", "agent": "ai-creator", "executor": "user"}
        )
        report_execution_trace(self.task.pk)
        send.assert_not_called()
        with patch.object(timezone, "now", return_value=self.start + timedelta(seconds=100)):
            report_execution_trace(self.task.pk)
        send.assert_not_called()
        with patch.object(timezone, "now", return_value=self.start + timedelta(seconds=121)):
            report_execution_trace(self.task.pk)
        send.assert_called_once()
        task, record, _, collected = send.call_args.args
        spans = list(execution_trace.build_spans(task, record.context, Resource({}), collected))
        for span in spans:
            self.assertNotIn("agent.info.code", span.attributes)
            self.assertNotIn("agent.session.executor", span.attributes)
            self.assertNotIn("async_task.starter_app", span.attributes)
        attrs = spans[-1].attributes
        self.assertEqual(attrs["async_task.creator_app"], "creator")
        self.assertFalse(attrs["async_task.context_complete"])
        self.assertEqual(attrs["async_task.data_completeness"], "unknown")
        self.assertEqual(attrs["execute_time"], 10)

    def web_action(self, action="start", success=True):
        from gcloud.taskflow3.apis.django import api

        request = RequestFactory().post(
            f"/taskflow/api/action/{action}/{self.project.pk}/",
            {"instance_id": self.task.pk},
            content_type="application/json",
        )
        request.user = SimpleNamespace(username="operator")
        with patch.object(api.env, "TASK_OPERATION_THROTTLE", False), patch.object(
            api, "bk_audit_add_event_on_commit"
        ), patch.object(TaskFlowInstance, "task_action", return_value={"result": success}) as dispatch:
            response = inspect.unwrap(api.task_action)(request, action, self.project.pk)
        dispatch.assert_called_once_with(action, "operator")
        self.assertEqual(json.loads(response.content)["result"], success)

    @patch.object(execution_trace, "export_task")
    def test_gateway_created_web_started_keeps_creator_and_execution(self, send):
        self.start = timezone.now() - timedelta(seconds=20)
        self.state("job", 0, 10)
        self.state("approval", 10, 20)
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(
            start_time=self.start, finish_time=timezone.now(), executor="operator"
        )
        capture(self.request, task=self.task)
        # 已投递的竞争启动请求不能遮蔽 Web 端确认的启动结果。
        start_options(self.request, task_id=self.task.pk)
        self.web_action()
        report_execution_trace(self.task.pk)
        send.assert_called_once()
        task, record, _, collected = send.call_args.args
        spans = list(execution_trace.build_spans(task, record.context, Resource({}), collected))
        for span in spans:
            self.assertEqual(span.attributes["async_task.start_source"], "web")
            self.assertEqual(span.attributes["async_task.creator_app"], "ai-test")
            self.assertEqual(span.attributes["agent.info.code"], "ai-test")
            self.assertEqual(span.attributes["agent.session.executor"], "user")
            self.assertNotIn("async_task.starter_app", span.attributes)
            self.assertEqual(span.context.trace_id, int("a" * 32, 16))
        self.assertEqual(spans[-1].attributes["async_task.executor"], "operator")
        self.assertTrue(spans[-1].attributes["async_task.data_complete"])
        self.assertEqual(spans[-1].attributes["execute_time"], 10)

    @patch.object(execution_trace, "export_task")
    def test_mcp_created_web_started_without_agent(self, send):
        TaskFlowInstance.objects.filter(pk=self.task.pk).update(create_method="mcp")
        self.request.app.bk_app_code = "v_mcp_shared"
        capture(self.request, task=self.task)
        self.web_action()
        report_execution_trace(self.task.pk)
        send.assert_called_once()
        record = send.call_args.args[1]
        self.assertEqual(record.context["start_source"], "web")
        self.assertEqual(record.context["caller"], "v_mcp_shared")
        self.assertNotIn("agent", record.context)
        self.assertNotIn("start_unconfirmed", record.context)

    def test_web_non_start_and_losing_start_do_not_replace_gateway(self):
        capture(self.request, task=self.task)
        self.assertTrue(self.start_request())
        original = TaskExecutionTrace.objects.get(task=self.task).context
        self.web_action("resume")
        self.web_action(success=False)
        self.assertEqual(TaskExecutionTrace.objects.get(task=self.task).context, original)

    def test_web_start_trace_write_failure_does_not_fail_start(self):
        with patch.object(
            TaskExecutionTrace.objects, "select_for_update", side_effect=OperationalError("busy")
        ) as lock:
            self.web_action()
        lock.assert_called_once()
        self.assertFalse(TaskExecutionTrace.objects.exists())

    def test_web_start_leaves_non_gateway_and_disabled_tasks_alone(self):
        with self.settings(TASK_EXECUTION_TRACE_ENABLED=False):
            self.web_action()
        for method in ("app", "periodic", "clocked"):
            TaskFlowInstance.objects.filter(pk=self.task.pk).update(create_method=method)
            self.web_action()
        self.assertFalse(TaskExecutionTrace.objects.exists())

    @patch.object(execution_trace, "export_task")
    def test_expired_reservation_and_failed_renewal_wait_for_start(self, send):
        from gcloud.analysis_statistics.trace_context import mark_starting, record_start

        capture(self.request, task=self.task)
        self.request.app.bk_app_code = "ai-real"
        started = timezone.now() - timedelta(seconds=20)
        with patch.object(timezone, "now", return_value=started - timedelta(seconds=180)):
            starter = start_options(self.request, task_id=self.task.pk)["headers"]["sops_start_context"]
        self.task.pipeline_instance.is_started = False
        with patch.object(TaskExecutionTrace.objects, "filter", side_effect=OperationalError("busy")), patch.object(
            TaskExecutionTrace.objects, "select_for_update", side_effect=OperationalError("busy")
        ):
            mark_starting(self.task, starter)
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(
            start_time=started, finish_time=timezone.now()
        )
        self.assertLess(TaskExecutionTrace.objects.get(task=self.task).starting_until, started)
        report_execution_trace(self.task.pk)
        send.assert_not_called()
        record_start(self.task, starter)
        with patch.object(timezone, "now", return_value=started + timedelta(seconds=51)), patch.object(
            tasks, "_publish_trace", side_effect=report_execution_trace.run
        ):
            tasks.sweep_execution_traces()
        report_execution_trace(self.task.pk, force=True)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1].context["agent"], "ai-real")

    def test_start_deadline_uses_later_fixed_time(self):
        record = TaskExecutionTrace(task=self.task)
        for seconds in (-60, 95, 160):
            record.starting_until = self.start + timedelta(seconds=seconds)
            self.assertEqual(
                execution_trace.start_confirmation_deadline(self.task, record),
                self.start + timedelta(seconds=max(120, seconds)),
            )

    def test_missing_context_recovers_gateway_creator_only(self):
        self.state("job", 0, 10)
        self.task.create_info = "ai-creator"
        for method in ("api", "mcp"):
            self.task.create_method = method
            for span in self.spans():
                self.assertEqual(span.attributes["async_task.creator_app"], "ai-creator")
                self.assertEqual(span.attributes["caller.app_code"], "ai-creator")
                self.assertNotIn("agent.info.code", span.attributes)
                self.assertNotIn("async_task.starter_app", span.attributes)
        self.task.create_method = "app"
        self.assertNotIn("async_task.creator_app", self.spans()[-1].attributes)

    @patch.object(execution_trace, "export_task")
    def test_web_start_recovers_creator_without_inferring_agent(self, send):
        TaskFlowInstance.objects.filter(pk=self.task.pk).update(create_info="ai-old")
        self.state("job", 0, 10)
        self.state("approval", 10, 20)
        self.web_action()
        report_execution_trace(self.task.pk)
        send.assert_called_once()
        task, record, _, collected = send.call_args.args
        spans = list(execution_trace.build_spans(task, record.context, Resource({}), collected))
        for span in spans:
            self.assertEqual(span.attributes["async_task.creator_app"], "ai-old")
            self.assertEqual(span.attributes["caller.app_code"], "ai-old")
            self.assertEqual(span.attributes["async_task.start_source"], "web")
            self.assertNotIn("async_task.starter_app", span.attributes)
            self.assertNotIn("agent.info.code", span.attributes)
        self.assertFalse(spans[-1].attributes["async_task.agent_identified"])
        self.assertFalse(spans[-1].attributes["async_task.context_complete"])
        self.assertEqual(spans[-1].attributes["async_task.data_completeness"], "unknown")

    def test_captured_creator_takes_precedence_over_create_info(self):
        self.task.create_info = "legacy"
        ctx = {"creator_app": "creator", "caller": "starter", "starter_app": "starter"}
        self.assertEqual(self.spans(ctx)[-1].attributes["async_task.creator_app"], "creator")
        self.assertEqual(self.spans({"caller": "creator"})[-1].attributes["async_task.creator_app"], "creator")

    @patch.object(execution_trace, "export_task")
    def test_web_onetime_does_not_require_start_marker(self, send):
        TaskFlowInstance.objects.filter(pk=self.task.pk).update(create_method="app")
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(
            start_time=timezone.now() - timedelta(seconds=1)
        )
        report_execution_trace(self.task.pk)
        send.assert_called_once()
        self.assertNotIn("start_unconfirmed", send.call_args.args[1].context)

    @patch.object(execution_trace, "export_task")
    def test_clocked_gateway_creator_does_not_require_start_marker(self, send):
        clock = ClockedTask.objects.create(project_id=self.project.id, template_id=1, plan_start_time=self.start)
        capture(self.request, clocked=clock)
        TaskFlowInstance.objects.filter(pk=self.task.pk).update(create_method="clocked")
        bind_clocked_task(clock, self.task)
        report_execution_trace(self.task.pk)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1].context["agent"], "ai-test")

    @patch.object(execution_trace, "export_task")
    def test_gateway_protects_creator_when_worker_cannot_write(self, send):
        from gcloud.analysis_statistics.trace_context import mark_starting, record_start

        self.request.app.bk_app_code = "ai-creator"
        capture(self.request, task=self.task)
        self.request.app.bk_app_code = "ai-real"
        starter = start_options(self.request, task_id=self.task.pk)["headers"]["sops_start_context"]
        self.assertIn("protected_until", starter)
        with self.assertNumQueries(0):
            mark_starting(self.task, starter)
        # 模拟排队后 Worker 续写标记的两条路径都不可用。
        self.task.pipeline_instance.is_started = False
        with patch.object(TaskExecutionTrace.objects, "filter", side_effect=OperationalError("busy")), patch.object(
            TaskExecutionTrace.objects, "select_for_update", side_effect=OperationalError("busy")
        ):
            mark_starting(self.task, dict(starter, protected_until=0))
        report_execution_trace(self.task.pk)
        send.assert_not_called()
        record_start(self.task, starter)
        report_execution_trace(self.task.pk)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1].context["agent"], "ai-real")
        self.assertNotIn("protected_until", send.call_args.args[1].context)

    def test_start_marker_failures_do_not_block_business_start(self):
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_started=False, is_finished=False)
        with patch.object(TaskExecutionTrace.objects, "filter", side_effect=OperationalError("busy")), patch.object(
            TaskExecutionTrace.objects, "select_for_update", side_effect=OperationalError("busy")
        ), patch.object(TaskFlowInstance, "task_action", return_value={"result": True}) as start:
            prepare_and_start_task.apply(
                args=[self.task.pk, self.project.pk, "user", self.project.tenant_id],
                throw=True,
                **start_options(self.request, task_id=self.task.pk),
            )
        start.assert_called_once_with("start", "user")

    def test_gateway_marker_is_scoped_and_failure_keeps_headers(self):
        capture(self.request, task=self.task)
        self.request.user.tenant_id = "another"
        for fail in (False, True):
            if fail:
                self.request.user.tenant_id = self.project.tenant_id
            error = (
                patch.object(TaskExecutionTrace.objects, "filter", side_effect=OperationalError("busy"))
                if fail
                else nullcontext()
            )
            with error:
                starter = start_options(self.request, task_id=self.task.pk)["headers"]["sops_start_context"]
            self.assertNotIn("protected_until", starter)
            self.assertEqual(starter["agent"], "ai-test")
            self.assertIsNone(TaskExecutionTrace.objects.get(task=self.task).starting_until)

    @patch.object(execution_trace, "export_task")
    def test_start_marker_write_error_and_fast_finish(self, send):
        from gcloud.analysis_statistics.trace_context import mark_starting, record_start

        self.request.app.bk_app_code = "ai-creator"
        capture(self.request, task=self.task)
        self.task.pipeline_instance.is_started = False
        with patch.object(TaskExecutionTrace.objects, "filter", side_effect=OperationalError("temporary")):
            mark_starting(self.task)
        self.task.pipeline_instance.is_started = True
        report_execution_trace(self.task.pk)
        send.assert_not_called()
        self.request.app.bk_app_code = "ai-real"
        record_start(self.task, start_options(self.request)["headers"]["sops_start_context"])
        report_execution_trace(self.task.pk)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1].context["agent"], "ai-real")

    @override_settings(TASK_TRACE_ENDPOINT="http://127.0.0.1:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace, "TaskSpanExporter")
    def test_starter_commits_during_collection(self, factory):
        from gcloud.analysis_statistics.trace_context import record_start

        self.state("job", 0, 10)
        self.state("approval", 10, 20)
        self.request.app.bk_app_code = "ai-creator"
        capture(self.request, task=self.task)
        self.request.app.bk_app_code = "ai-real"
        self.request.META["HTTP_TRACEPARENT"] = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
        starter = start_options(self.request)["headers"]["sops_start_context"]
        collect = execution_trace.collect_attempts

        def finish_start(*args, **kwargs):
            yield from collect(*args, **kwargs)
            record_start(self.task, starter)

        TaskExecutionTrace.objects.filter(task=self.task).update(starting_until=timezone.now() - timedelta(seconds=1))
        with patch.object(execution_trace, "collect_attempts", side_effect=finish_start):
            report_execution_trace(self.task.pk)
        sent = factory.return_value.send_batch
        sent.assert_called_once()
        for span in sent.call_args.args[0]:
            self.assertEqual(span.attributes.get("agent.info.code"), "ai-real")
            self.assertEqual(span.context.trace_id, int("1" * 32, 16))
        self.assertEqual(sent.call_args.args[0][-1].parent.span_id, int("2" * 16, 16))

    @patch.object(execution_trace, "export_task")
    def test_start_protection_appears_after_lease_acquired(self, send):
        from gcloud.analysis_statistics.trace_context import mark_starting, record_start

        self.task.pipeline_instance.is_started = False
        policy = execution_trace.classification_policy()

        def start_before_freeze():
            mark_starting(self.task)
            return policy

        with patch.object(execution_trace, "classification_policy", side_effect=start_before_freeze):
            report_execution_trace(self.task.pk)
        send.assert_not_called()
        row = TaskExecutionTrace.objects.get(task=self.task)
        self.assertIsNone(row.lease_until)
        self.assertGreater(row.next_attempt_at, timezone.now())
        self.assertEqual(row.failures, 0)
        record_start(self.task, start_options(self.request)["headers"]["sops_start_context"])
        report_execution_trace(self.task.pk)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1].context["agent"], "ai-test")

    @patch.object(execution_trace, "export_task")
    def test_late_confirmation_before_retry_preserves_frozen_policy(self, send):
        from gcloud.analysis_statistics.trace_context import record_start

        capture(self.request, task=self.task)
        TaskExecutionTrace.objects.filter(task=self.task).update(starting_until=timezone.now() - timedelta(seconds=1))
        send.side_effect = execution_trace.CollectorUnavailable("retry")
        with self.assertRaises(execution_trace.CollectorUnavailable):
            report_execution_trace(self.task.pk)
        first = send.call_args.args[1].context
        self.assertTrue(first["start_unconfirmed"])
        saved = TaskExecutionTrace.objects.get(task=self.task).context
        self.assertEqual(saved["agent"], "ai-test")
        self.assertNotIn("start_unconfirmed", saved)
        self.request.app.bk_app_code = "ai-winner"
        record_start(self.task, start_options(self.request)["headers"]["sops_start_context"])
        self.retry_due()
        send.side_effect = None
        with patch.object(execution_trace, "classification_policy", side_effect=AssertionError):
            report_execution_trace(self.task.pk)
        confirmed = send.call_args.args[1].context
        self.assertNotIn("start_unconfirmed", confirmed)
        self.assertEqual(confirmed["agent"], "ai-winner")
        self.assertEqual(confirmed["classification"], first["classification"])

    @patch.object(execution_trace, "export_task")
    def test_losing_request_cannot_hide_confirmed_starter(self, send):
        from gcloud.analysis_statistics.trace_context import mark_starting, record_start

        self.task.pipeline_instance.is_started = False
        mark_starting(self.task)
        record_start(self.task, start_options(self.request)["headers"]["sops_start_context"])
        # 竞争请求读到的是启动前的任务，可能在成功归属写入之后才打上启动标记。
        mark_starting(self.task)
        report_execution_trace(self.task.pk)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1].context["agent"], "ai-test")

    @patch.object(execution_trace, "export_task")
    def test_abandoned_start_does_not_block_export(self, send):
        self.state("job", 0, 10)
        self.state("approval", 10, 20)
        capture(self.request, task=self.task)
        TaskExecutionTrace.objects.filter(task=self.task).update(starting_until=timezone.now() - timedelta(seconds=1))
        report_execution_trace(self.task.pk)
        send.assert_called_once()
        node, _, root = self.spans(send.call_args.args[1].context)
        self.assertEqual(root.attributes["async_task.creator_app"], "ai-test")
        self.assertNotIn("agent.info.code", node.attributes)
        self.assertNotIn("agent.info.code", root.attributes)
        self.assertFalse(root.attributes["async_task.context_complete"])
        self.assertFalse(root.attributes["async_task.data_complete"])
        self.assertEqual(root.attributes["async_task.data_completeness"], "unknown")
        self.assertEqual(root.attributes["execute_time"], 10)
