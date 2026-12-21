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
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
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


@override_settings(TASK_EXECUTION_TRACE_ENABLED=True, TASK_TRACE_AGENT_PLUGINS={"agent_tool"})
class TaskTraceTest(TestCase):
    def setUp(self):
        execution_trace.breaker.succeeded()
        self.addCleanup(execution_trace.breaker.succeeded)
        self.start = timezone.now().replace(microsecond=0)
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
        report_execution_trace(self.task.pk)
        self.assertEqual([row[2] for row in sent], [0, 1, 1])
        self.assertGreater(sent[1][1], sent[0][1])
        self.assertEqual(sent[1][0], sent[2][0])
        rec = TaskExecutionTrace.objects.get(task=self.task)
        self.assertIsNotNone(rec.reported_at)
        self.assertIsNone(rec.next_attempt_at)

    @patch.object(execution_trace, "export_task", side_effect=execution_trace.CollectorUnavailable("busy"))
    def test_circuit_stops_worker_queries_and_recovers(self, send):
        for _ in range(3):
            with self.assertRaises(execution_trace.CollectorUnavailable):
                report_execution_trace(self.task.pk)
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

    def test_queue_routes(self):
        from celery import current_app

        for task in (tasks.report_execution_trace, tasks.sweep_execution_traces):
            self.assertEqual(current_app.amqp.router.route({}, task.name)["queue"].name, "task_execution_trace")
        self.assertEqual(
            current_app.amqp.router.route({}, tasks.pipeline_archive_statistics_task.name)["queue"].name, "default"
        )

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

    @patch.object(execution_trace, "export_task")
    def test_abandoned_start_does_not_block_export(self, send):
        TaskExecutionTrace.objects.create(task=self.task, starting_until=timezone.now() - timedelta(seconds=1))
        report_execution_trace(self.task.pk)
        send.assert_called_once()
