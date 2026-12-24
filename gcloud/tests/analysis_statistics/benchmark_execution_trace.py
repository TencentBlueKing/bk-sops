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

# 手动运行的隔离压测，按专用 Worker 的线程池并发导出到本机 OTLP。
import os
import resource
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Lock
from unittest.mock import patch

import grpc
from django.db import connection, connections
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2, trace_service_pb2_grpc
from pipeline.eri.models import State

from gcloud.analysis_statistics.models import TaskExecutionTrace
from gcloud.analysis_statistics.tasks import report_execution_trace
from gcloud.analysis_statistics.trace_context import capture, record_start, request_context
from gcloud.tests.analysis_statistics.test_execution_trace import TraceFixtures, activity


class Receiver(trace_service_pb2_grpc.TraceServiceServicer):
    def __init__(self):
        self.lock = Lock()
        self.bytes = self.calls = self.nodes = self.summaries = 0
        self.totals = []

    def Export(self, request, context):
        batch = request.resource_spans[0].scope_spans[0].spans
        size = request.ByteSize()
        with self.lock:
            self.calls += 1
            self.bytes += size
            self.nodes += len(batch)
            if batch[-1].name == "async_task.execution":
                self.nodes -= 1
                self.summaries += 1
                self.totals.append(next(a.value.int_value for a in batch[-1].attributes if a.key == "execute_time"))
        return trace_service_pb2.ExportTraceServiceResponse()


@override_settings(TASK_EXECUTION_TRACE_ENABLED=True)
class TraceLoad(TraceFixtures, TransactionTestCase):
    def prepare(self, index, count):
        key = f"root-{index}"
        task = self.create_task(key, {f"{key}-{i}": activity("job") for i in range(count)})
        for offset in range(0, count, 500):
            State.objects.bulk_create(
                [
                    State(
                        root_id=key,
                        node_id=f"{key}-{i}",
                        name="FINISHED",
                        version=f"v{i}",
                        started_time=self.start,
                        archived_time=self.start + timedelta(seconds=15),
                    )
                    for i in range(offset, min(offset + 500, count))
                ]
            )
        capture(self.request, task=task)
        record_start(task, request_context(self.request))
        return task.pk

    @patch.dict("os.environ", {"BKAPP_TASK_TRACE_TOKEN": "local-test", "BKAPP_TASK_TRACE_DATA_ID": "1"})
    def test_concurrent_exports(self):
        if connection.vendor == "sqlite":
            with connection.cursor() as cursor:
                if not cursor.execute("PRAGMA database_list").fetchone()[2]:
                    self.fail("并发压测需为 SQLite 配置独立的文件型测试库，详见 docs/design/task-execution-trace.md")
        count = int(os.getenv("TRACE_BENCH_NODES", "10000"))
        workers = int(os.getenv("TRACE_BENCH_WORKERS", "4"))
        ids = [self.prepare(i, count) for i in range(workers)]
        receiver = Receiver()
        ready = Barrier(workers)

        def sqlite_write_transaction(execute, sql, params, many, context):
            # SQLite 不支持行锁。先申请写事务，避免多个读事务同时升级时直接报错。
            if connection.vendor == "sqlite" and sql == "BEGIN":
                sql = "BEGIN IMMEDIATE"
            return execute(sql, params, many, context)

        def export(pk):
            try:
                with connection.execute_wrapper(sqlite_write_transaction), CaptureQueriesContext(connection) as queries:
                    ready.wait(timeout=30)
                    started = time.monotonic()
                    report_execution_trace(pk)
                    elapsed = time.monotonic() - started
                return round(elapsed, 3), sum(q["sql"].startswith("SELECT") for q in queries)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(workers) as pool, ThreadPoolExecutor(workers) as rpc:
            server = grpc.server(rpc)
            trace_service_pb2_grpc.add_TraceServiceServicer_to_server(receiver, server)
            port = server.add_insecure_port("127.0.0.1:0")
            server.start()
            try:
                with self.settings(TASK_TRACE_ENDPOINT=f"http://127.0.0.1:{port}"):
                    start = time.monotonic()
                    results = list(pool.map(export, ids))
                    wall = time.monotonic() - start
            finally:
                server.stop(0).wait()
        self.assertEqual(receiver.nodes, workers * count)
        self.assertEqual(receiver.summaries, workers)
        self.assertEqual(receiver.totals, [15] * workers)
        self.assertEqual(TaskExecutionTrace.objects.filter(task_id__in=ids, reported_at__isnull=False).count(), workers)
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024)
        print(
            f"TRACE_BENCH {workers}x{count} wall={wall:.3f}s per_task_seconds_selects={results} "
            f"rpc={receiver.calls} bytes={receiver.bytes} process_peak={rss:.1f}MiB",
            flush=True,
        )
