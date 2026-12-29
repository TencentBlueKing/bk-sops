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
from contextlib import ExitStack, nullcontext
from datetime import timedelta
from threading import BoundedSemaphore, get_ident
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from celery.contrib.testing.app import TestApp as CeleryTestApp
from celery.contrib.testing.app import setup_default_app
from celery.contrib.testing.worker import start_worker
from celery.result import allow_join_result
from celery.signals import task_postrun, task_prerun
from django.conf import settings
from django.db import OperationalError, connections
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.trace import SpanKind, StatusCode
from pipeline.eri.models import ExecutionHistory, Process, State
from pipeline.models import PipelineInstance, Snapshot, TreeInfo

from gcloud.analysis_statistics import execution_trace, tasks
from gcloud.analysis_statistics.tasks import pipeline_archive_statistics_task, report_execution_trace
from gcloud.analysis_statistics.trace_context import (
    capture,
    clocked_extra_info,
    eligible,
    read_context,
    record_start,
    request_context,
    start_options,
)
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

    def capture_task(self):
        self.task.extra_info = json.dumps({"keys_in_constants_parameter": ["key"], **capture(self.request)})
        TaskFlowInstance.objects.filter(pk=self.task.pk).update(extra_info=self.task.extra_info)

    def context(self):
        self.task.refresh_from_db()
        return read_context(self.task.extra_info)

    def spans(self, context=None):
        return list(execution_trace.build_spans(self.task, context or {}, Resource({})))


@override_settings(TASK_EXECUTION_TRACE_ENABLED=True)
class TaskTraceWorkerTest(TraceFixtures, TransactionTestCase):
    def test_real_worker_manual_gateway_start(self):
        self.run_start_race(manual=True)

    def test_real_worker_keeps_winning_starter(self):
        self.run_start_race()

    def test_real_worker_combined_start_wins_against_split_start(self):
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
    def run_start_race(self, factory, *, combined_caller=None, legacy=False, manual=False):
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_started=False, is_finished=False)
        creator = combined_caller or "creator"
        self.request.app.bk_app_code = creator
        if manual:
            TaskFlowInstance.objects.filter(pk=self.task.pk).update(
                create_method="app", template_source="project", extra_info='{"keys_in_constants_parameter":["key"]}'
            )
        else:
            self.capture_task()
        # 两条消息都在引擎启动前准备好，实际归属取决于消费结果。
        messages = []
        for caller, trace_id in (("ai-winner", "1"), ("ai-loser", "2")):
            self.request.app.bk_app_code = caller
            self.request.META["HTTP_TRACEPARENT"] = "00-" + trace_id * 32 + "-" + "3" * 16 + "-01"
            messages.append(start_options(self.request))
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

        def claim(action, username, before_run=None):
            worker_threads.append(get_ident())
            won = PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id, is_started=False).update(
                is_started=True
            )
            if won and before_run:
                tree = TreeInfo.objects.create()
                PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(tree_info=tree)
                before_run(tree.pk)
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
                        with patch.object(
                            tasks.TaskCommandDispatcher, "get_task_status", return_value={"result": False}
                        ):
                            self.assertEqual(archive.delay("root").get(timeout=10), not manual)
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
        context = self.context()
        self.assertEqual(json.loads(self.task.extra_info)["keys_in_constants_parameter"], ["key"])
        self.assertEqual(context.get("agent"), "ai-winner")
        self.assertEqual(context["starter_app"], "ai-winner")
        self.assertEqual(context["creator_app"], None if manual else creator)
        self.assertEqual(context["trace_id"], "1" * 32)
        self.assertEqual(context["parent_id"], "3" * 16)


@override_settings(TASK_EXECUTION_TRACE_ENABLED=True, TASK_TRACE_AGENT_PLUGINS={"agent_tool"})
class TaskTraceTest(TraceFixtures, TestCase):
    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    def test_legacy_message_requires_tenant_in_multi_tenant_mode(self):
        with patch.object(TaskFlowInstance, "task_action") as start, self.assertRaisesRegex(ValueError, "tenant"):
            prepare_and_start_task.apply(args=[self.task.pk, self.project.pk, "user"], throw=True)
        start.assert_not_called()

    @override_settings(TASK_TRACE_AGENT_APPS={})
    def test_shared_agent_must_be_mapped_and_have_upstream(self):

        self.state("job", 0, 0.8)
        self.state("approval", 1, 5)
        self.request.META["HTTP_X_AGENT_CODE"] = "ai-untrusted"
        for caller in ("bkaidev", "v_mcp_shared"):
            self.request.app.bk_app_code = caller
            attrs = self.spans(request_context(self.request))[-1].attributes
            self.assertNotIn("agent.info.code", attrs)
            self.assertEqual(attrs["async_task.unknown_reason"], "agent_unidentified")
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
            self.assertEqual(attrs["async_task.unknown_reason"], "upstream_missing")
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

    def set_graph(self, gateways, activities, edges, **extra):
        graph = {
            "gateways": gateways,
            "activities": activities,
            "flows": {str(i): {"source": src, "target": dst} for i, (src, dst) in enumerate(edges)},
            **extra,
        }
        self.task.pipeline_instance.execution_snapshot = Snapshot.objects.create_snapshot(graph)
        return graph

    def test_lost_optional_path_is_distinguishable_from_observed_work(self):
        self.set_graph(
            {"g": {"type": "ExclusiveGateway"}},
            {"optional": activity("job"), "shared": activity("job")},
            [("g", "optional"), ("optional", "shared"), ("g", "shared")],
        )
        self.state("g", 0, 1)
        optional = self.state("optional", 1, 61)
        self.state("shared", 61, 62)
        root = self.spans()[-1].attributes
        self.assertEqual(root["async_task.effective_duration_ms"], 61000)
        self.assertFalse(root["async_task.branch_inferred"])

        optional.delete()
        with self.assertNumQueries(4):
            spans = self.spans()
        root = spans[-1].attributes
        self.assertTrue(root["async_task.data_complete"])
        self.assertTrue(root["async_task.branch_inferred"])
        self.assertEqual(root["async_task.effective_duration_ms"], 1000)
        self.assertTrue(all("async_task.branch_inferred" not in span.attributes for span in spans[:-1]))

    def test_observed_exclusive_entry_also_reaches_direct_target(self):
        self.set_graph(
            {"g": {"type": "ExclusiveGateway"}},
            {n: activity("job") for n in ("a", "mid", "b", "shared")},
            [("g", "a"), ("a", "mid"), ("mid", "shared"), ("g", "b"), ("b", "shared"), ("g", "shared")],
        )
        self.state("g", 0, 1)
        self.state("a", 1, 2)
        mid = self.state("mid", 2, 3)
        self.state("shared", 3, 4)
        with self.assertNumQueries(4):
            root = self.spans()[-1].attributes
        self.assertEqual(root["async_task.unvisited_node_count"], 1)
        self.assertTrue(root["async_task.data_complete"])
        self.assertFalse(root["async_task.branch_inferred"])
        mid.delete()
        self.assertEqual(self.spans()[-1].attributes["async_task.unknown_node_count"], 2)

    def test_exclusive_shared_target_requires_consistent_path(self):
        self.set_graph(
            {"g": {"type": "ExclusiveGateway"}},
            {n: activity("job") for n in ("a", "b", "shared")},
            [("g", n) for n in ("a", "b", "shared")] + [("a", "shared"), ("b", "shared")],
        )
        self.state("g", 0, 1)
        self.state("a", 1, 3)
        shared = self.state("shared", 3, 4)
        self.assertEqual(self.spans()[-1].attributes["async_task.unvisited_node_count"], 1)
        State.objects.filter(pk=shared.pk).update(started_time=self.start + timedelta(seconds=2))
        self.assertEqual(self.spans()[-1].attributes["async_task.unknown_node_count"], 1)
        self.set_graph(
            {"g": {"type": "ExclusiveGateway"}},
            {n: activity("job") for n in ("a", "b", "shared")},
            [("g", n) for n in ("a", "b", "shared")] + [(n, "end") for n in ("a", "b", "shared")],
        )
        self.assertEqual(self.spans()[-1].attributes["async_task.unvisited_node_count"], 0)

    def test_parallel_fork_count_matches_but_process_ended_on_other_branch(self):
        self.set_graph(
            {"g": {"type": "ConditionalParallelGateway"}, "join": {"type": "ConvergeGateway"}},
            {n: activity("job") for n in ("a", "b", "tail")},
            [("g", "a"), ("a", "join"), ("g", "b"), ("b", "tail"), ("tail", "join")],
        )
        self.state("g", 0, 1)
        self.state("a", 1, 2)
        self.state("join", 3, 4)
        proc = Process.objects.create(
            parent_id=1, root_pipeline_id="root", destination_id="join", current_node_id="a", dead=True, priority=1
        )
        self.assertTrue(self.spans()[-1].attributes["async_task.data_complete"])
        for position in ("b", "tail"):
            Process.objects.filter(pk=proc.pk).update(current_node_id=position)
            with self.subTest(position=position), self.assertNumQueries(5):
                root = self.spans()[-1].attributes
                self.assertEqual(root["async_task.unknown_reason"], "node_path_unconfirmed")
                self.assertEqual(root["async_task.unknown_node_count"], 2)
                self.assertEqual(root["async_task.unvisited_node_count"], 0)

    def test_direct_join_with_nested_and_unentered_subprocesses(self):
        # 线上两次同模板 MCP 任务：主流程旁路 3 个定义，未进入的子流程内 2 个，已进入的子流程内旁路 2 个。
        inner = self.set_graph(
            {"inner": {"type": "ExclusiveGateway"}},
            {n: activity("job") for n in ("x", "y", "finish")},
            [("inner", "x"), ("x", "y"), ("y", "finish"), ("inner", "finish")],
        )
        self.set_graph(
            {"choice": {"type": "ExclusiveGateway"}, "join": {"type": "ConvergeGateway"}},
            {
                "a": activity("job"),
                "b": activity("job"),
                "unused": {
                    "type": "SubProcess",
                    "pipeline": {"activities": {"u": activity("job"), "v": activity("job")}},
                },
                "sub": {"type": "SubProcess", "pipeline": inner},
            },
            [("choice", "a"), ("a", "unused"), ("unused", "b"), ("b", "join"), ("choice", "join"), ("join", "sub")],
        )
        self.state("choice", 0, 1)
        self.state("join", 1, 2)
        self.state("sub", 2, 10)
        self.state("inner", 3, 4)
        self.state("finish", 5, 9)
        self.task.create_method = "mcp"
        with self.assertNumQueries(4):
            spans = self.spans(request_context(self.request))
        root = spans[-1].attributes
        self.assertTrue(root["async_task.agent_identified"])
        self.assertTrue(root["async_task.data_complete"])
        self.assertEqual(root["async_task.unvisited_node_count"], 7)
        self.assertTrue(root["async_task.branch_inferred"])
        self.assertEqual(root["async_task.unknown_node_count"], 0)
        self.assertEqual(root["async_task.effective_duration_ms"], 4000)
        self.assertEqual(len(spans), 6)
        self.assertNotIn("async_task.unknown_reason", root)

    def test_nested_direct_join_and_missing_active_entry(self):
        # 子流程内部直达共享节点。若另一分支中途出现执行记录，则不能掩盖入口记录的缺失。
        inner = self.set_graph(
            {"choice": {"type": "ExclusiveGateway"}},
            {n: activity("job") for n in ("a", "b", "shared")},
            [("choice", "a"), ("a", "b"), ("b", "shared"), ("choice", "shared")],
        )
        self.set_graph({}, {"sub": {"type": "SubProcess", "pipeline": inner}}, [])
        self.state("sub", 0, 10)
        self.state("choice", 1, 2)
        self.state("shared", 6, 9)
        self.assertEqual(self.spans()[-1].attributes["async_task.unvisited_node_count"], 2)
        self.state("b", 3, 4)
        root = self.spans()[-1].attributes
        self.assertEqual(root["async_task.unknown_node_count"], 1)
        self.assertEqual(root["async_task.unknown_reason"], "node_path_unconfirmed")

    def test_nested_choices_share_five_way_end_event(self):
        gateways = {str(i): {"type": "ExclusiveGateway"} for i in range(4)}
        edges = [(str(i), "end") for i in range(4)] + [(str(i), str(i + 1)) for i in range(3)]
        self.set_graph(
            gateways, {"last": activity("job")}, edges + [("3", "last"), ("last", "end")], end_event={"id": "end"}
        )
        self.state("0", 0, 1)
        self.assertFalse(self.spans()[-1].attributes["async_task.data_complete"])
        self.state("end", 2, 3)
        spans = self.spans()
        self.assertEqual(len(spans), 2)
        self.assertEqual(spans[-1].attributes["async_task.unvisited_node_count"], 4)
        self.assertTrue(spans[-1].attributes["async_task.branch_inferred"])
        self.assertTrue(spans[-1].attributes["async_task.data_complete"])

    def test_direct_join_rejects_earlier_or_unrelated_exit(self):
        self.set_graph(
            {"choice": {"type": "ExclusiveGateway"}},
            {n: activity("job") for n in ("a", "shared", "outside")},
            [("choice", "a"), ("a", "shared"), ("choice", "shared"), ("outside", "shared")],
        )
        self.state("outside", 0, 1)
        self.state("choice", 2, 3)
        shared = self.state("shared", 1, 2)
        self.assertEqual(self.spans()[-1].attributes["async_task.unknown_node_count"], 1)
        State.objects.filter(pk=shared.pk).update(
            started_time=self.start + timedelta(seconds=4), archived_time=self.start + timedelta(seconds=5)
        )
        self.assertEqual(self.spans()[-1].attributes["async_task.unknown_node_count"], 1)

    def test_shared_entry_and_early_end_from_nested_choice(self):
        # 两条线上流程的嵌套互斥网关：两支回到共享活动，第三支直接结束。
        self.set_graph(
            {"outer": {"type": "ExclusiveGateway"}, "inner": {"type": "ExclusiveGateway"}},
            {key: activity("job") for key in ("a", "b", "c", "d", "shared", "last")},
            [
                ("outer", "shared"),
                ("outer", "a"),
                ("a", "inner"),
                ("inner", "b"),
                ("inner", "c"),
                ("inner", "d"),
                ("b", "shared"),
                ("c", "shared"),
                ("d", "end"),
                ("shared", "last"),
                ("last", "end"),
            ],
            end_event={"id": "end"},
        )
        self.state("outer", 0, 1)
        self.state("shared", 1, 2)
        self.state("last", 2, 3)
        self.assertEqual(self.spans()[-1].attributes["async_task.unknown_node_count"], 5)
        self.state("end", 3, 4)
        self.assertEqual(self.spans()[-1].attributes["async_task.unvisited_node_count"], 5)

    def test_conditional_parallel_subprocess_direct_to_join(self):
        # 外层并行仅进入第一个子流程，子流程的条件并行又直接汇聚。
        inner = self.set_graph(
            {
                "cond": {"type": "ConditionalParallelGateway", "converge_gateway_id": "exit"},
                "exit": {"type": "ConvergeGateway"},
            },
            {"x": activity("job")},
            [("cond", "x"), ("cond", "exit"), ("x", "exit")],
        )
        self.set_graph(
            {
                "fork": {"type": "ConditionalParallelGateway", "converge_gateway_id": "join"},
                "join": {"type": "ConvergeGateway"},
            },
            {
                "a": {"type": "SubProcess", "pipeline": inner},
                "b": {"type": "SubProcess", "pipeline": {"activities": {"y": activity("job")}}},
            },
            [("fork", "a"), ("fork", "b"), ("a", "join"), ("b", "join")],
        )
        self.state("fork", 0, 1)
        self.state("a", 1, 4)
        self.state("cond", 1, 2)
        self.state("exit", 2, 3)
        self.state("join", 4, 5)
        proc = dict(parent_id=1, root_pipeline_id="root", priority=1, dead=True)
        outer = Process.objects.create(destination_id="join", current_node_id="a", **proc)
        child = Process.objects.create(destination_id="exit", current_node_id="x", **proc)
        self.assertEqual(self.spans()[-1].attributes["async_task.unknown_node_count"], 1)
        Process.objects.filter(pk=child.pk).update(current_node_id="exit")
        with self.assertNumQueries(5):
            root = self.spans()[-1].attributes
        self.assertEqual(root["async_task.unvisited_node_count"], 3)
        self.assertTrue(root["async_task.data_complete"])
        self.assertFalse(root["async_task.branch_inferred"])
        Process.objects.filter(pk=outer.pk).update(current_node_id="y")
        root = self.spans()[-1].attributes
        self.assertEqual(root["async_task.unknown_node_count"], 2)
        self.assertEqual(root["async_task.unvisited_node_count"], 1)

    def test_repeated_choice_does_not_guess_which_round_took_the_branch(self):
        # 线上循环先后走过多个出口。即使每次尝试都在，也没有逐轮分支记录。
        self.set_graph(
            {"choice": {"type": "ExclusiveGateway"}},
            {n: activity("job") for n in ("a", "b", "c")},
            [("choice", "a"), ("choice", "b"), ("choice", "c"), ("a", "choice"), ("b", "choice"), ("c", "end")],
            end_event={"id": "end"},
        )
        self.state("choice", 6, 7, loop=3)
        for loop, start in [(1, 0), (2, 3)]:
            ExecutionHistory.objects.create(
                node_id="choice",
                version=f"v{loop}",
                loop=loop,
                retry=0,
                skip=False,
                started_time=self.start + timedelta(seconds=start),
                archived_time=self.start + timedelta(seconds=start + 1),
            )
        self.state("a", 1, 2)
        self.state("c", 7, 8)
        root = self.spans()[-1].attributes
        self.assertEqual(root["async_task.unvisited_node_count"], 0)
        self.assertEqual(root["async_task.unknown_reason"], "node_path_unconfirmed")

    def test_conditional_parallel_checks_forks_and_preserves_gaps(self):
        self.set_graph(
            {
                "fork": {"type": "ConditionalParallelGateway", "converge_gateway_id": "join"},
                "join": {"type": "ConvergeGateway"},
            },
            {n: activity("job") for n in ("a", "b", "c", "after")},
            [("fork", n) for n in "abc"] + [(n, "join") for n in "abc"] + [("join", "after")],
        )
        self.state("fork", 0, 1)
        self.state("a", 1, 4)
        self.state("b", 2, 5)
        self.state("join", 5, 6)
        self.assertEqual(self.spans()[-1].attributes["async_task.unvisited_node_count"], 0)
        fork = dict(parent_id=1, root_pipeline_id="root", destination_id="join", priority=1)
        Process.objects.create(dead=True, current_node_id="a", **fork)
        child = Process.objects.create(dead=False, current_node_id="b", **fork)
        self.assertEqual(self.spans()[-1].attributes["async_task.unvisited_node_count"], 0)
        Process.objects.filter(pk=child.pk).update(dead=True)
        root = self.spans()[-1].attributes
        self.assertEqual(root["async_task.unvisited_node_count"], 1)
        self.assertEqual(root["async_task.unknown_node_count"], 1)
        self.state("after", 6, 7)
        self.assertTrue(self.spans()[-1].attributes["async_task.data_complete"])
        Process.objects.create(dead=True, **fork)
        self.assertEqual(self.spans()[-1].attributes["async_task.unknown_node_count"], 1)

    def test_ten_way_conditional_parallel_with_nested_choices(self):
        # 一个入口被选中。未走区域内还有互斥和条件并行，两个入口共用下游节点。
        gateways = {
            "fork": {"type": "ConditionalParallelGateway", "converge_gateway_id": "join"},
            "join": {"type": "ConvergeGateway"},
            "choice": {"type": "ExclusiveGateway"},
            "inner": {"type": "ConditionalParallelGateway", "converge_gateway_id": "merge"},
            "merge": {"type": "ConvergeGateway"},
        }
        activities = {str(i): activity("job") for i in range(8)}
        activities.update({k: activity("job") for k in ["x", "y", "z", "shared"]})
        edges = [("fork", str(i)) for i in range(8)] + [(str(i), "join") for i in range(8)]
        edges.extend(
            [
                ("fork", "choice"),
                ("fork", "inner"),
                ("choice", "x"),
                ("choice", "y"),
                ("x", "shared"),
                ("y", "shared"),
                ("shared", "join"),
                ("inner", "z"),
                ("inner", "merge"),
                ("z", "merge"),
                ("merge", "join"),
            ]
        )
        self.set_graph(gateways, activities, edges)
        self.state("fork", 0, 1)
        self.state("0", 1, 3)
        self.state("join", 3, 4)
        Process.objects.create(
            parent_id=1, root_pipeline_id="root", current_node_id="0", destination_id="join", priority=1, dead=True
        )
        root = self.spans()[-1].attributes
        self.assertEqual(root["async_task.unvisited_node_count"], 14)
        self.assertTrue(root["async_task.data_complete"])

    def test_all_conditional_branches_present_do_not_query_processes(self):
        self.set_graph(
            {"fork": {"type": "ConditionalParallelGateway"}, "join": {"type": "ConvergeGateway"}},
            {"a": activity("job"), "b": activity("job")},
            [("fork", "a"), ("fork", "b"), ("a", "join"), ("b", "join")],
        )
        for i, key in enumerate(["fork", "a", "b", "join"]):
            self.state(key, i, i + 1)
        with self.assertNumQueries(4):
            self.assertTrue(self.spans()[-1].attributes["async_task.data_complete"])

    def test_nested_conditional_parallel_single_query_for_many_gateways(self):
        gateways, activities, edges = {}, {}, []
        for i in range(10):
            fork, join, a, b = (f"{name}{i}" for name in ("fork", "join", "a", "b"))
            gateways[fork] = {"type": "ConditionalParallelGateway"}
            gateways[join] = {"type": "ConvergeGateway"}
            activities.update({a: activity("job"), b: activity("job")})
            edges.extend([(fork, a), (fork, b), (a, join), (b, join)])
            if i:
                edges.append((f"join{i-1}", fork))
            self.state(fork, 3 * i, 3 * i + 1)
            self.state(a, 3 * i + 1, 3 * i + 2)
            self.state(join, 3 * i + 2, 3 * i + 3)
            Process.objects.create(parent_id=1, root_pipeline_id="root", destination_id=join, priority=1, dead=True)
        inner = self.set_graph(gateways, activities, edges)
        self.set_graph({}, {"sub": {"type": "SubProcess", "pipeline": inner}}, [])
        self.state("sub", 0, 31)
        with self.assertNumQueries(5):
            root = self.spans()[-1].attributes
        self.assertEqual(root["async_task.unvisited_node_count"], 10)
        self.assertTrue(root["async_task.data_complete"])

    @patch.object(execution_trace, "export_task")
    def test_legacy_mcp_and_split_start_reason_priority(self, send):
        self.state("job", 0, 1)
        for method, extra in (("mcp", None), ("api", json.dumps(capture(self.request)))):
            TaskFlowInstance.objects.filter(pk=self.task.pk).update(create_method=method, extra_info=extra)
            report_execution_trace(self.task.pk)
            task, ctx, collected = send.call_args[0]
            spans = list(execution_trace.build_spans(task, ctx, Resource({}), collected))
            self.assertEqual(spans[-1].attributes["async_task.unknown_reason"], "start_unconfirmed")
            self.assertEqual(spans[-1].attributes["async_task.unknown_node_count"], 1)
            self.assertNotIn("async_task.unknown_reason", spans[0].attributes)
            self.assertNotIn("agent.info.code", spans[-1].attributes)
        self.state("approval", 2, 3, retry=1)
        attrs = self.spans({"start_unconfirmed": True})[-1].attributes
        self.assertEqual(attrs["async_task.data_completeness"], "incomplete")
        self.assertEqual(attrs["async_task.unknown_reason"], "missing_execution")
        self.assertFalse(attrs["async_task.context_complete"])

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

        self.state("job", 0, 5)
        self.state("approval", 5, 86450)
        job, approval, root = self.spans(request_context(self.request))
        sql = (Path(__file__).resolve().parents[3] / "docs/design/task-execution-trace.sql").read_text()
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute(
            """CREATE TABLE task_spans (name, app_code, tenant_id, execution_id, finish_time_ms,
            upstream_trace_id, upstream_span_id, agent_code, executor, task_status, data_completeness,
            effective_duration_ms, node_count, node_execution_id, branch_inferred)"""
        )

        def receive(span):
            a = span.attributes
            db.execute(
                "INSERT INTO task_spans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                    a.get("async_task.branch_inferred"),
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
        db.execute("UPDATE task_spans SET branch_inferred=1 WHERE rowid=2")
        self.assertEqual(result(), ("conflict", None))
        for inferred in (1, None):
            db.execute("UPDATE task_spans SET branch_inferred=?", (inferred,))
            self.assertEqual(result(), ("complete", None))
        db.execute("UPDATE task_spans SET effective_duration_ms=42 WHERE rowid=2")
        self.assertEqual(result(), ("conflict", None))

    def manual_start(self, run, source="project"):
        from gcloud.taskflow3.domains.dispatchers import task as dispatcher

        TaskFlowInstance.objects.filter(pk=self.task.pk).update(
            create_method="app", template_source=source, current_flow="execute_task"
        )
        with ExitStack() as stack:
            for name in ("pre_taskflow_start", "taskflow_started", "format_web_data_to_pipeline", "SystemObject"):
                stack.enter_context(patch.object(dispatcher, name))
            for name in ("get_pipeline_context", "get_project_constants_context"):
                stack.enter_context(patch.object(dispatcher, name, return_value={}))
            # 保留引擎每次启动创建新 TreeInfo 的行为，只省略测试快照缺失的流程图遍历。
            stack.enter_context(patch.object(PipelineInstance, "_get_node_id_set"))
            stack.enter_context(patch.object(dispatcher.bamboo_engine_api, "run_pipeline", side_effect=run))
            stack.enter_context(patch("gcloud.taskflow3.celery.tasks.start_trace", return_value=ExitStack()))
            prepare_and_start_task.apply(
                args=[self.task.pk, self.project.pk, "user", self.project.tenant_id],
                throw=True,
                **start_options(self.request),
            )

    @override_settings(ENABLE_OTEL_TRACE=False, TASK_TRACE_AGENT_APPS={})
    @patch.object(execution_trace, "export_task")
    def test_manual_mcp_short_task_archives_before_start_returns(self, send):
        # 复现手动创建的项目流程，约 570ms 结束，归档和采集均先于启动调用返回。
        self.request.app.bk_app_code = "v_mcp_shared"
        self.task = self.create_task("brief", {"message": activity("wechat_work_send_message")})
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_started=False, is_finished=False)
        self.state("message", 0.217, 0.474, root="brief")

        def finish(**kwargs):
            PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(
                start_time=self.start, finish_time=self.start + timedelta(milliseconds=570), is_finished=True
            )
            pipeline_archive_statistics_task("brief")
            return SimpleNamespace(result=True, message="")

        with patch.object(tasks.TaskCommandDispatcher, "get_task_status", return_value={"result": False}), patch.object(
            tasks.report_execution_trace, "apply_async", side_effect=lambda args, **kw: report_execution_trace(*args)
        ) as enqueue:
            self.manual_start(finish)
        enqueue.assert_called_once()
        send.assert_called_once()
        task, context, collected = send.call_args[0]
        node, root = execution_trace.build_spans(task, context, Resource({}), collected)
        self.assertEqual(root.end_time - root.start_time, 570000000)
        self.assertEqual(root.context.trace_id, int("a" * 32, 16))
        self.assertEqual(root.parent.span_id, int("b" * 16, 16))
        self.assertEqual(node.parent.span_id, root.context.span_id)
        self.assertEqual(root.attributes["async_task.create_method"], "app")
        self.assertEqual(root.attributes["async_task.start_source"], "mcp")
        self.assertEqual(root.attributes["async_task.starter_app"], "v_mcp_shared")
        self.assertNotIn("async_task.creator_app", root.attributes)
        self.assertNotIn("agent.info.code", root.attributes)

    @override_settings(ENABLE_OTEL_TRACE=False, TASK_TRACE_AGENT_APPS={})
    @patch.object(tasks.report_execution_trace, "apply_async")
    def test_manual_plain_api_never_enqueues_even_with_cli_and_traceparent(self, enqueue):
        self.request.app.bk_app_code = "api-client"
        self.request.META.update(HTTP_USER_AGENT="bk-cli/1.0", HTTP_X_AGENT_CODE="ai-test")
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_started=False, is_finished=False)
        self.manual_start([SimpleNamespace(result=True, message="")])
        self.assertEqual(self.context(), {})
        self.assertTrue(self.task.pipeline_instance.is_started)
        with patch.object(tasks.TaskCommandDispatcher, "get_task_status", return_value={"result": False}):
            pipeline_archive_statistics_task("root")
            # 旧版本留下的普通 API 启动记录也不能归入 Agent。
            TaskFlowInstance.objects.filter(pk=self.task.pk).update(
                extra_info=json.dumps({"_apm_context": {"start_source": "api", "starter_app": "api-client"}})
            )
            pipeline_archive_statistics_task("root")
        enqueue.assert_not_called()

    @override_settings(ENABLE_OTEL_TRACE=False, TASK_TRACE_AGENT_APPS={"mapped-client": "ai-mapped"})
    def test_manual_api_failed_start_and_retry(self):
        original = '{"other":1}'
        TaskFlowInstance.objects.filter(pk=self.task.pk).update(extra_info=original)
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_started=False, is_finished=False)
        for failure in (RuntimeError("failed"), SimpleNamespace(result=False, message="failed", exc_trace="")):
            self.manual_start([failure], "common")
            self.assertEqual(self.context(), {})
            self.assertEqual(self.task.extra_info, original)
            self.assertFalse(self.task.pipeline_instance.is_started)
        self.request.app.bk_app_code = "mapped-client"
        self.request.META = {}
        self.manual_start([SimpleNamespace(result=True, message="")], "common")
        context = self.context()
        self.assertEqual(context["start_source"], "api")
        self.assertEqual(context["starter_app"], "mapped-client")
        self.assertEqual(context["agent"], "ai-mapped")
        self.assertTrue(eligible(self.task))
        self.assertEqual(json.loads(self.task.extra_info)["other"], 1)
        self.request.app.bk_app_code = "ai-loser"
        self.manual_start([RuntimeError("must not run")], "common")
        self.assertEqual(self.context(), context)
        self.assertTrue(eligible(self.task))

    @override_settings(ENABLE_OTEL_TRACE=False, TASK_TRACE_AGENT_APPS={})
    def test_manual_failed_start_preserves_concurrent_business_update(self):
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_started=False, is_finished=False)

        def fail(**kwargs):
            data = json.loads(TaskFlowInstance.objects.get(pk=self.task.pk).extra_info)
            data["business"] = 42
            TaskFlowInstance.objects.filter(pk=self.task.pk).update(extra_info=json.dumps(data))
            return SimpleNamespace(result=False, message="failed", exc_trace="")

        self.manual_start(fail)
        self.assertEqual(self.context(), {})
        self.assertEqual(json.loads(self.task.extra_info), {"business": 42})
        self.assertFalse(self.task.pipeline_instance.is_started)

    @override_settings(ENABLE_OTEL_TRACE=False, TASK_TRACE_AGENT_APPS={})
    @patch.object(tasks.report_execution_trace, "apply_async")
    @patch.object(execution_trace, "export_task")
    def test_manual_plain_retry_rejects_failed_agent_even_if_rollback_lost(self, send, enqueue):
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_started=False, is_finished=False)
        saved = []

        def fail(**kwargs):
            saved.append(TaskFlowInstance.objects.get(pk=self.task.pk).extra_info)
            raise RuntimeError("failed")

        self.manual_start(fail)
        # 模拟撤回写库失败，或其他业务回写了失败尝试期间读取的完整旧值。
        TaskFlowInstance.objects.filter(pk=self.task.pk).update(extra_info=saved[0])
        self.request.app.bk_app_code = "ordinary"
        self.manual_start([SimpleNamespace(result=True, message="")])
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_finished=True)
        self.assertEqual(self.context()["agent"], "ai-test")
        self.assertTrue(self.task.pipeline_instance.is_started)
        self.assertFalse(eligible(self.task))
        with patch.object(tasks.TaskCommandDispatcher, "get_task_status", return_value={"result": False}):
            pipeline_archive_statistics_task("root")
        enqueue.assert_not_called()
        report_execution_trace(self.task.pk)
        send.assert_not_called()

    @override_settings(ENABLE_OTEL_TRACE=False, TASK_TRACE_AGENT_APPS={})
    def test_manual_mcp_retry_does_not_inherit_failed_agent(self):
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_started=False, is_finished=False)
        saved = []

        def fail(**kwargs):
            saved.append(TaskFlowInstance.objects.get(pk=self.task.pk).extra_info)
            raise RuntimeError("failed")

        self.manual_start(fail)
        TaskFlowInstance.objects.filter(pk=self.task.pk).update(extra_info=saved[0])
        self.request.app.bk_app_code = "v_mcp_shared"
        self.request.META["HTTP_TRACEPARENT"] = "00-" + "c" * 32 + "-" + "d" * 16 + "-01"
        self.manual_start([SimpleNamespace(result=True, message="")])
        ctx = self.context()
        self.assertTrue(eligible(self.task))
        self.assertEqual(ctx["trace_id"], "c" * 32)
        self.assertNotIn("agent", ctx)
        self.assertNotIn("executor", ctx)
        self.assertNotIn("agent.info.code", self.spans(ctx)[-1].attributes)

    @override_settings(ENABLE_OTEL_TRACE=False)
    def test_manual_trace_write_failure_does_not_block_engine(self):
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_started=False, is_finished=False)
        with patch("gcloud.analysis_statistics.trace_context.record_start", side_effect=OperationalError("offline")):
            self.manual_start([SimpleNamespace(result=True, message="")])
        self.assertEqual(self.context(), {})
        self.assertTrue(self.task.pipeline_instance.is_started)
        self.assertFalse(eligible(self.task))

    def test_manual_gateway_scope(self):
        self.task.template_source = "project"
        self.task.create_method = "app"
        for raw in (None, "invalid", "[]", '{"_apm_context":{"start_source":"web"}}'):
            self.task.extra_info = raw
            self.assertFalse(eligible(self.task))
        self.task.extra_info = '{"_apm_context":{"start_source":"api"}}'
        self.assertFalse(eligible(self.task))
        self.task.extra_info = json.dumps(
            {"_apm_context": {"start_source": "api", "starter_app": "ordinary", "agent": "ai-other", "executor": "u"}}
        )
        self.assertFalse(eligible(self.task))
        self.task.extra_info = '{"_apm_context":{"start_source":"mcp"}}'
        self.assertFalse(eligible(self.task))
        self.task.pipeline_instance.tree_info_id = 23
        self.task.extra_info = '{"_apm_context":{"start_source":"mcp","start_tree_id":23}}'
        self.assertTrue(eligible(self.task))
        with self.settings(TASK_EXECUTION_TRACE_ENABLED=False):
            self.assertFalse(eligible(self.task))
        for method in ("periodic", "mobile", "app_maker"):
            self.task.create_method = method
            self.assertFalse(eligible(self.task))
        self.task.create_method = "app"
        self.task.is_child_taskflow = True
        self.assertFalse(eligible(self.task))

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
        self.task.create_method = "clocked"
        ctx = read_context(clocked_extra_info(clock, capture(self.request))["extra_info"])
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

    def test_independent_child_direct_exit_marks_root_inferred(self):
        self.task = self.create_task("parent", {"sub": activity("subprocess_plugin")})
        self.state("sub", 0, 100, "parent")
        child = self.create_task("child", {}, True)
        TaskFlowRelation.objects.create(root_task_id=self.task.id, parent_task_id=self.task.id, task_id=child.id)
        TaskCallBackRecord.objects.create(
            task_id=child.id, url="", extra_info=json.dumps({"node_id": "sub", "node_version": "vsub"})
        )
        snapshot = Snapshot.objects.create_snapshot(
            {
                "gateways": {"g": {"type": "ExclusiveGateway"}},
                "activities": {"optional": activity("job"), "shared": activity("job")},
                "flows": {
                    "1": {"source": "g", "target": "optional"},
                    "2": {"source": "optional", "target": "shared"},
                    "3": {"source": "g", "target": "shared"},
                },
            }
        )
        PipelineInstance.objects.filter(pk=child.pipeline_instance_id).update(execution_snapshot=snapshot)
        self.state("g", 0, 1, "child")
        self.state("shared", 1, 2, "child")
        root = self.spans()[-1].attributes
        self.assertTrue(root["async_task.data_complete"])
        self.assertTrue(root["async_task.branch_inferred"])
        self.assertEqual(root["async_task.unvisited_node_count"], 1)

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

    @override_settings(TASK_EXECUTION_TRACE_ENABLED=False)
    def test_disabled(self):
        with self.assertNumQueries(0):
            self.assertEqual(capture(self.request), {})
            self.assertEqual(start_options(self.request), {})
            execution_trace.report(self.task)

    def start_request(self, success=True):
        options = start_options(self.request)
        with patch.object(TaskFlowInstance, "task_action", return_value={"result": success}) as start:
            prepare_and_start_task.apply(
                args=[self.task.pk, self.project.pk, "user", self.request.user.tenant_id], throw=True, **options
            )
            return start.called

    def test_start_does_not_replace_agent_with_gateway_or_bad_header(self):
        self.capture_task()
        self.request.app.bk_app_code = "api-client"
        self.request.META["HTTP_TRACEPARENT"] = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
        self.assertTrue(self.start_request())
        ctx = self.context()
        self.assertEqual(ctx["trace_id"], "a" * 32)
        self.assertEqual(ctx["agent"], "ai-test")
        self.assertEqual(ctx["starter_app"], "api-client")

    def test_only_actual_starter_wins_without_traceparent(self):
        self.request.app.bk_app_code = "creator"
        self.capture_task()
        self.request.app.bk_app_code = "ai-winner"
        self.request.META.clear()
        self.start_request()
        self.request.app.bk_app_code = "ai-loser"
        self.request.META["HTTP_TRACEPARENT"] = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
        self.start_request(False)
        ctx = self.context()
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
        self.assertEqual(self.context(), {})
        self.request.user.tenant_id = self.project.tenant_id
        self.assertTrue(self.start_request())
        ctx = self.context()
        self.assertEqual(ctx["agent"], "ai-ops")
        self.assertEqual(ctx["start_source"], "mcp")
        self.assertEqual(ctx["trace_id"], "a" * 32)

    def test_missing_clocked_context_is_unknown(self):
        for source in ("web", "unknown"):
            clock = ClockedTask.objects.create(project_id=self.project.pk, template_id=1, plan_start_time=self.start)
            params = capture() if source == "web" else {}
            info = clocked_extra_info(clock, params)
            self.assertEqual(read_context(info["extra_info"])["source"], source)

    def test_unverified_clocked_task_never_inherits_agent(self):
        self.task.create_method = "clocked"
        self.state("job", 0, 10)
        self.state("approval", 10, 20)
        for project, task in ((self.project.pk + 1, self.task.pk), (self.project.pk, self.task.pk + 1)):
            clock = ClockedTask.objects.create(
                project_id=project, task_id=task, template_id=1, plan_start_time=self.start
            )
            self.task.create_info = str(clock.pk)
            clock.task_params = json.dumps(capture(self.request))
            clock.save(update_fields=["task_params"])
            root = self.spans()[-1]
            self.assertNotIn("agent.info.code", root.attributes)
            self.assertFalse(root.attributes["async_task.context_complete"])
            self.assertFalse(root.attributes["async_task.data_complete"])
            self.assertEqual(root.attributes["async_task.unknown_reason"], "clocked_context_missing")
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
        self.assertEqual(root.attributes["async_task.unknown_reason"], "missing_child")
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

    @patch.object(tasks.pipeline_archive_statistics_task, "delay")
    def test_signal_queries_independent_of_node_count(self, archive):
        from gcloud.analysis_statistics.signals import handlers

        with self.settings(TASK_EXECUTION_TRACE_ENABLED=False), self.assertNumQueries(0):
            handlers.pipeline_instance_finish_handler(PipelineInstance, "root")
        with self.assertNumQueries(0):
            handlers.pipeline_instance_finish_handler(PipelineInstance, "root")
            handlers.pipeline_instance_revoke_handler(PipelineInstance, "root")
        self.assertEqual(archive.call_count, 3)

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

    def test_real_otlp_export_to_local_receiver(self):
        self.check_receiver(False)

    def test_real_partial_rejection_stops_without_retry(self):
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
        record_start(self.task, request_context(self.request))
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
                    else:
                        report_execution_trace(self.task.id)
            finally:
                server.stop(grace=0).wait()
        self.assertEqual([s.name for s in received], ["async_task.node.execution", "async_task.execution"])
        self.assertEqual(received[0].parent_span_id, received[1].span_id)
        self.assertEqual(received[1].trace_id, bytes.fromhex("a" * 32))
        self.assertEqual(received[1].parent_span_id, bytes.fromhex("b" * 16))
        self.assertEqual({a.key: a.value.int_value for a in received[1].attributes}["execute_time"], 27)

    @patch.object(execution_trace, "export_task", side_effect=execution_trace.CollectorUnavailable("busy"))
    def test_circuit_stops_worker_queries_and_recovers(self, send):
        for _ in range(3):
            with self.assertRaises(execution_trace.CollectorUnavailable):
                report_execution_trace(self.task.pk)
        with self.assertNumQueries(0):
            report_execution_trace(self.task.pk)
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

    @override_settings(TASK_EXECUTION_TRACE_ENABLED=False)
    def test_disabled_keeps_original_onetime_archive(self):
        with patch.object(
            tasks.TaskCommandDispatcher, "get_task_status", return_value={"result": False}
        ) as get_status, patch.object(tasks.report_execution_trace, "apply_async") as enqueue:
            self.assertFalse(pipeline_archive_statistics_task("root"))
        get_status.assert_called_once()
        enqueue.assert_not_called()
        self.assertEqual(self.context(), {})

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
        self.capture_task()
        # 已投递的竞争启动请求不能遮蔽 Web 端确认的启动结果。
        start_options(self.request)
        self.web_action()
        report_execution_trace(self.task.pk)
        send.assert_called_once()
        task, context, collected = send.call_args.args
        spans = list(execution_trace.build_spans(task, context, Resource({}), collected))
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
        self.capture_task()
        self.web_action()
        report_execution_trace(self.task.pk)
        send.assert_called_once()
        context = send.call_args.args[1]
        self.assertEqual(context["start_source"], "web")
        self.assertEqual(context["caller"], "v_mcp_shared")
        self.assertNotIn("agent", context)
        self.assertNotIn("start_unconfirmed", context)

    def test_web_non_start_and_losing_start_do_not_replace_gateway(self):
        self.capture_task()
        self.assertTrue(self.start_request())
        original = self.context()
        self.web_action("resume")
        self.web_action(success=False)
        self.assertEqual(self.context(), original)

    def test_web_start_trace_write_failure_does_not_fail_start(self):
        with patch.object(TaskFlowInstance.objects, "filter", side_effect=OperationalError("busy")) as lock:
            self.web_action()
        lock.assert_called_once()
        self.assertEqual(self.context(), {})

    def test_web_start_leaves_non_gateway_and_disabled_tasks_alone(self):
        with self.settings(TASK_EXECUTION_TRACE_ENABLED=False):
            self.web_action()
        for method in ("app", "periodic", "clocked"):
            TaskFlowInstance.objects.filter(pk=self.task.pk).update(create_method=method)
            self.web_action()
        self.assertEqual(self.context(), {})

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
        task, context, collected = send.call_args.args
        spans = list(execution_trace.build_spans(task, context, Resource({}), collected))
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
        self.assertNotIn("start_unconfirmed", send.call_args[0][1])

    @patch.object(execution_trace, "export_task")
    def test_early_finish_does_not_guess_starter(self, send):
        self.capture_task()
        report_execution_trace(self.task.pk)
        ctx = send.call_args[0][1]
        self.assertTrue(ctx["start_unconfirmed"])
        self.assertEqual(ctx["creator_app"], "ai-test")
        self.assertNotIn("agent", ctx)
        self.assertNotIn("trace_id", ctx)

    @patch.object(execution_trace, "export_task")
    def test_gateway_task_removed_before_start_refresh(self, send):
        self.capture_task()
        self.state("job", 0, 1)
        self.state("approval", 1, 2)
        collect = execution_trace.collect_attempts

        def collect_then_archive(*args, **kwargs):
            attempts = list(collect(*args, **kwargs))
            TaskFlowInstance.objects.filter(pk=self.task.pk).delete()
            return attempts

        with patch.object(execution_trace, "collect_attempts", side_effect=collect_then_archive):
            report_execution_trace(self.task.pk)
        task, context, collected = send.call_args[0]
        spans = list(execution_trace.build_spans(task, context, Resource({}), collected))
        self.assertEqual(len(spans), 3)
        self.assertEqual(context["creator_app"], "ai-test")
        self.assertNotIn("agent", context)
        self.assertNotIn("trace_id", context)
        self.assertEqual(spans[-1].attributes["async_task.unknown_reason"], "start_unconfirmed")

    @patch.object(execution_trace, "export_task")
    def test_start_commits_during_collection(self, send):
        self.capture_task()

        def collect(*args, **kwargs):
            self.request.app.bk_app_code = "ai-real"
            record_start(self.task, request_context(self.request))
            return []

        with patch.object(execution_trace, "collect_attempts", side_effect=collect):
            report_execution_trace(self.task.pk)
        self.assertEqual(send.call_args[0][1]["agent"], "ai-real")

    def test_stale_or_malformed_extra_info_never_overwrites_business_data(self):
        self.capture_task()
        for raw in ('{"other":1}', "not-json", "[]"):
            TaskFlowInstance.objects.filter(pk=self.task.pk).update(extra_info=raw)
            record_start(self.task, request_context(self.request))
            self.task.refresh_from_db()
            self.assertEqual(self.task.extra_info, raw)
            self.assertEqual(read_context(raw), {})

    def test_serializer_hides_internal_context_and_preserves_existing_fields(self):
        from gcloud.core.apis.drf.serilaziers.taskflow_instance import RetrieveTaskFlowInstanceSerializer

        self.capture_task()
        serializer = RetrieveTaskFlowInstanceSerializer(self.task)
        with patch.object(serializer, "get_pipeline_tree", return_value="{}"):
            data = serializer.data
        self.assertEqual(json.loads(data["extra_info"]), {"keys_in_constants_parameter": ["key"]})
        self.assertEqual(data["constants_info"]["keys_in_constants_parameter"], ["key"])
        supplied = '{"custom":1,"_apm_context":{"agent":"ai-evil"}}'
        self.assertEqual(json.loads(RetrieveTaskFlowInstanceSerializer().validate_extra_info(supplied)), {"custom": 1})
        self.assertEqual(read_context(serializer.validate_extra_info(supplied))["agent"], "ai-test")

    @patch.object(tasks.report_execution_trace, "apply_async", side_effect=RuntimeError("offline"))
    def test_publish_failure_does_not_skip_statistics(self, publish):
        TaskFlowInstance.objects.filter(pk=self.task.pk).update(template_id="42", template_source="project")
        with patch.object(tasks, "_save_task_statistics") as save, patch.object(
            tasks.TaskCommandDispatcher, "get_task_status", return_value={"result": False}
        ):
            pipeline_archive_statistics_task("root")
        publish.assert_called_once()
        save.assert_called_once()

    @patch.object(execution_trace, "export_task")
    def test_export_does_not_write_or_trigger_statistics(self, send):
        from django.test.utils import CaptureQueriesContext

        record_start(self.task, request_context(self.request))
        with CaptureQueriesContext(connections["default"]) as queries:
            report_execution_trace(self.task.pk)
        self.assertTrue(all(q["sql"].lstrip().upper().startswith("SELECT") for q in queries))
        send.assert_called_once()

    @patch.object(execution_trace, "COLLECT_SECONDS", 0)
    @patch.object(execution_trace, "export_task")
    def test_collection_timeout_drops_without_sending(self, send):
        with self.assertRaises(TimeoutError):
            report_execution_trace(self.task.pk)
        send.assert_not_called()

    @override_settings(TASK_TRACE_ENDPOINT="http://localhost:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace, "BATCH_SIZE", 1)
    @patch.object(execution_trace, "TaskSpanExporter")
    def test_failed_batch_stops_before_summary_without_compensation(self, factory):
        self.state("job", 0, 10)
        self.state("approval", 10, 20)
        exporter = factory.return_value
        exporter.send_batch.side_effect = [None, execution_trace.CollectorUnavailable()]
        with self.assertRaises(execution_trace.CollectorUnavailable):
            report_execution_trace(self.task.pk)
        self.assertEqual(exporter.send_batch.call_count, 2)
        for call in exporter.send_batch.call_args_list:
            self.assertEqual(call[0][0][0].name, "async_task.node.execution")
        exporter.shutdown.assert_called_once()

    @override_settings(TASK_TRACE_ENDPOINT="http://localhost:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace, "EXPORT_SECONDS", 0)
    @patch.object(execution_trace, "TaskSpanExporter")
    @patch.object(tasks, "_trace_slots", BoundedSemaphore(1))
    def test_export_timeout_shuts_down(self, factory):
        with self.assertRaises(TimeoutError):
            report_execution_trace(self.task.pk)
        factory.return_value.shutdown.assert_called_once()
        factory.return_value.send_batch.assert_not_called()

        self.assertTrue(tasks._trace_slots.acquire(blocking=False))
        tasks._trace_slots.release()
        with patch.object(execution_trace, "EXPORT_SECONDS", 45):
            report_execution_trace(self.task.pk)
        factory.return_value.send_batch.assert_called_once()

    def test_clone_removes_only_internal_trace_context(self):
        self.capture_task()
        with patch.object(PipelineInstance, "clone", return_value=PipelineInstance()), patch.object(
            TaskFlowInstance, "save"
        ):
            cloned = self.task.clone("user")
        self.assertEqual(json.loads(cloned.extra_info), {"keys_in_constants_parameter": ["key"]})

    def test_invalid_context_capture_fails_open(self):
        with patch("gcloud.analysis_statistics.trace_context.request_context", side_effect=RuntimeError("bad context")):
            self.assertEqual(capture(self.request), {})
            self.assertEqual(start_options(self.request), {})

    def test_clocked_parameters_are_not_a_source_of_agent_identity(self):
        clock = ClockedTask.objects.create(
            project_id=self.project.pk,
            template_id=1,
            plan_start_time=self.start,
            task_params=json.dumps({"_apm_context": {"agent": "ai-fake"}}),
        )
        ctx = read_context(clocked_extra_info(clock, {})["extra_info"])
        self.assertEqual(ctx["source"], "unknown")
        self.assertNotIn("agent", ctx)
        with self.settings(TASK_EXECUTION_TRACE_ENABLED=False):
            self.assertEqual(clocked_extra_info(clock, capture(self.request)), {})

    def test_fast_create_attaches_context_only_when_enabled(self):
        from gcloud.apigw.views import fast_create_task

        self.request.params_json = {"name": "test", "pipeline_tree": {"activities": {}}}
        with patch.object(TaskFlowInstance.objects, "create_pipeline_instance"), patch.object(
            TaskFlowInstance.objects, "create"
        ) as create, patch.object(fast_create_task, "bk_audit_add_event_on_commit"):
            for enabled in (True, False):
                with self.settings(TASK_EXECUTION_TRACE_ENABLED=enabled):
                    result = inspect.unwrap(fast_create_task.fast_create_task)(self.request, self.project.pk)
                self.assertTrue(result["result"])
                fields = create.call_args[1]
                self.assertEqual(fields["template_source"], "onetime")
                if enabled:
                    self.assertEqual(read_context(fields["extra_info"])["agent"], "ai-test")
                else:
                    self.assertNotIn("extra_info", fields)

    def test_gateway_schedule_keeps_private_context_out_of_business_params(self):
        from gcloud.apigw.views import create_clocked_task
        from gcloud.clocked_task.models import DjangoCeleryBeatPeriodicTask

        self.request.body = json.dumps(
            {
                "task_name": "trace-check",
                "plan_start_time": (timezone.now() + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S%z"),
                "task_parameters": {"constants": {}, "template_schemes_id": []},
            }
        )
        template = SimpleNamespace(id=1, name="test")
        with patch.object(create_clocked_task.TaskTemplate.objects, "get", return_value=template), patch.object(
            create_clocked_task, "bk_audit_add_event_on_commit"
        ):
            result = inspect.unwrap(create_clocked_task.create_clocked_task)(self.request, template.id, self.project.pk)
        self.assertTrue(result["result"], result)
        clock = ClockedTask.objects.get(pk=result["data"]["id"])
        message = json.loads(DjangoCeleryBeatPeriodicTask.objects.get(pk=clock.clocked_task_id).kwargs)
        self.assertEqual(message["_apm_context"]["trace_id"], "a" * 32)
        self.assertEqual(message["_apm_context"]["agent"], "ai-test")
        self.assertNotIn("_apm_context", json.loads(clock.task_params))
        self.assertNotIn("_apm_context", result["data"]["task_parameters"])
