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
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.trace import SpanKind, StatusCode
from pipeline.eri.models import ExecutionHistory, State
from pipeline.models import PipelineInstance, Snapshot

from gcloud.analysis_statistics import execution_trace
from gcloud.analysis_statistics.models import TaskExecutionTrace
from gcloud.analysis_statistics.tasks import pipeline_archive_statistics_task, report_execution_trace
from gcloud.analysis_statistics.trace_context import bind_clocked_task, capture, eligible
from gcloud.clocked_task.models import ClockedTask
from gcloud.core.models import Project
from gcloud.taskflow3.models import TaskCallBackRecord, TaskFlowInstance, TaskFlowRelation


def activity(code):
    return {"type": "ServiceActivity", "name": "节点", "component": {"code": code, "version": "v1.0"}}


@override_settings(TASK_EXECUTION_TRACE_ENABLED=True, TASK_TRACE_AGENT_PLUGINS={"agent_tool"})
class TaskTraceTest(TestCase):
    def setUp(self):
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
        with self.assertNumQueries(3):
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
        enqueue.assert_called_once_with(args=[self.task.id])

    @override_settings(TASK_EXECUTION_TRACE_ENABLED=False)
    def test_disabled(self):
        with self.assertNumQueries(0):
            capture(self.request, task=self.task)
            execution_trace.report(self.task)

    @override_settings(TASK_TRACE_ENDPOINT="http://localhost:4317")
    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "dummy", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    @patch.object(execution_trace, "BATCH_SIZE", 1)
    @patch.object(execution_trace, "OTLPSpanExporter")
    def test_export_retry_and_duplicate(self, factory):
        self.state("job", 0, 10)
        capture(self.request, task=self.task)
        exporter = factory.return_value
        exporter.export = Mock(
            side_effect=[SpanExportResult.FAILURE, SpanExportResult.SUCCESS, SpanExportResult.SUCCESS]
        )
        with self.assertRaises(RuntimeError):
            execution_trace.report(self.task)
        report_execution_trace(self.task.pk)
        report_execution_trace(self.task.pk)
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(exporter.export.call_count, 3)
        first, retry, root = [call.args[0][0] for call in exporter.export.call_args_list]
        self.assertEqual(first.context, retry.context)
        self.assertEqual(first.parent.span_id, root.context.span_id)
        self.assertTrue(TaskExecutionTrace.objects.get(task=self.task).reported_at)

    def test_start_does_not_replace_agent_with_gateway_or_bad_header(self):
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_started=False)
        capture(self.request, task=self.task)
        expected = TaskExecutionTrace.objects.get(task=self.task).context
        self.request.app.bk_app_code = "api-client"
        self.request.META["HTTP_TRACEPARENT"] = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
        capture(self.request, start_id=self.task.id)
        self.assertEqual(TaskExecutionTrace.objects.get(task=self.task).context, expected)
        self.request.app.bk_app_code = "ai-test"
        self.request.META["HTTP_TRACEPARENT"] = "broken"
        capture(self.request, start_id=self.task.id)
        self.assertEqual(TaskExecutionTrace.objects.get(task=self.task).context, expected)
        self.request.META["HTTP_TRACEPARENT"] = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
        capture(self.request, start_id=self.task.id)
        self.assertEqual(TaskExecutionTrace.objects.get(task=self.task).context["trace_id"], "1" * 32)

    @override_settings(TASK_TRACE_AGENT_APPS={"v_mcp_test": "ai-ops"})
    def test_mcp_mapping_and_tenant(self):
        self.request.app.bk_app_code = "v_mcp_test"
        PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id).update(is_started=False)
        self.request.user.tenant_id = "another"
        capture(self.request, start_id=self.task.pk)
        self.assertFalse(TaskExecutionTrace.objects.exists())
        self.request.user.tenant_id = self.project.tenant_id
        capture(self.request, start_id=self.task.pk)
        ctx = TaskExecutionTrace.objects.get(task=self.task).context
        self.assertEqual(ctx["agent"], "ai-ops")
        self.assertEqual(ctx["source"], "mcp")

    def test_large_snapshot_reads_only_two_history_batches(self):
        self.task = self.create_task("large", {str(i): activity("job") for i in range(501)})
        self.state("500", 0, 10, "large")
        with self.assertNumQueries(4):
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
    @patch.object(execution_trace, "OTLPSpanExporter")
    def test_dedicated_endpoint_requires_own_data_id(self, factory):
        with self.assertRaisesRegex(ValueError, "BKAPP_TASK_TRACE_DATA_ID"):
            execution_trace.report(self.task)
        factory.assert_not_called()
        record = TaskExecutionTrace.objects.get(task=self.task)
        self.assertIsNone(record.reported_at)
        self.assertIsNone(record.lease_until)

    def test_real_otlp_export_to_local_receiver(self):
        from concurrent.futures import ThreadPoolExecutor

        import grpc
        from opentelemetry.proto.collector.trace.v1 import trace_service_pb2, trace_service_pb2_grpc

        received = []

        class Collector(trace_service_pb2_grpc.TraceServiceServicer):
            def Export(self, request, context):
                received.extend(request.resource_spans[0].scope_spans[0].spans)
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
                    report_execution_trace(self.task.id)
            finally:
                server.stop(grace=0).wait()
        self.assertEqual([s.name for s in received], ["async_task.node.execution", "async_task.execution"])
        self.assertEqual(received[0].parent_span_id, received[1].span_id)
        self.assertEqual(received[1].trace_id, bytes.fromhex("a" * 32))
        self.assertEqual(received[1].parent_span_id, bytes.fromhex("b" * 16))
        self.assertEqual({a.key: a.value.int_value for a in received[1].attributes}["execute_time"], 27)
