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

import shlex
from datetime import timedelta
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

import yaml
from celery import current_app
from celery.contrib.testing.app import TestApp as CeleryTestApp
from celery.contrib.testing.app import setup_default_app
from celery.contrib.testing.worker import start_worker
from celery.result import allow_join_result
from django.conf import settings
from django.contrib import admin
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone
from pipeline.contrib.statistics import tasks as old_tasks
from pipeline.contrib.statistics.models import (
    ComponentExecuteData,
    ComponentInTemplate,
    InstanceInPipeline,
    TemplateInPipeline,
)
from pipeline.models import PipelineInstance, PipelineTemplate, Snapshot, TemplateVersion

from gcloud.analysis_statistics import tasks
from gcloud.analysis_statistics.data_migrate.models import MigrateLog
from gcloud.analysis_statistics.data_migrate.tasks import migrate_schedule
from gcloud.analysis_statistics.models import TaskflowExecutedNodeStatistics, TaskflowStatistics
from gcloud.contrib.cleaner.tasks import clear_statistics_info, filter_clean_task_instances
from gcloud.taskflow3.models import TaskFlowRelation
from gcloud.tests.analysis_statistics.test_execution_trace import TraceFixtures


@override_settings(TASK_EXECUTION_TRACE_ENABLED=False)
class StatisticsWorkerTest(TestCase):
    def test_old_instance_signals_stay_off_and_new_archive_runs_once(self):
        with patch.object(old_tasks.pipeline_post_save_statistics_task, "delay") as old_save, patch.object(
            old_tasks.pipeline_archive_statistics_task, "delay"
        ) as old_archive, patch.object(tasks.pipeline_archive_statistics_task, "delay") as archive:
            for action in ("set_finished", "set_revoked"):
                instance = PipelineInstance.objects.create(instance_id=action)
                getattr(PipelineInstance.objects, action)(instance.instance_id)
                archive.assert_called_once_with(instance_id=action)
                archive.reset_mock()
            old_save.assert_not_called()
            old_archive.assert_not_called()
        self.assertFalse(InstanceInPipeline.objects.exists())

    def test_template_save_preserves_old_counts_and_nodes_and_tracks_version(self):
        stats = TemplateInPipeline.objects.create(template_id="tpl", atom_total=3, subprocess_total=1, gateways_total=2)
        node = ComponentInTemplate.objects.create(template_id="tpl", node_id="old", component_code="old")
        template = PipelineTemplate.objects.create(
            template_id="tpl", snapshot=Snapshot.objects.create_snapshot({"activities": {}})
        )
        template.save()
        stats.refresh_from_db()
        self.assertEqual(stats.atom_total, 3)
        self.assertTrue(ComponentInTemplate.objects.filter(pk=node.pk).exists())
        self.assertTrue(TemplateVersion.objects.filter(template=template).exists())

    @patch("gcloud.contrib.cleaner.tasks.get_tenant_configs")
    def test_retention_only_cleans_new_statistics(self, configs):
        configs.return_value = [
            {
                "tenant_id": "default",
                "settings": {
                    "ENABLE_CLEAN_EXPIRED_STATISTICS": True,
                    "STATISTICS_VALIDITY_DAY": 7,
                    "CLEAN_EXPIRED_STATISTICS_BATCH_NUM": 10,
                },
            }
        ]
        old = timezone.now() - timedelta(days=30)
        saved = ComponentExecuteData.objects.create(instance_id="historical", started_time=old, archived_time=old)
        task = TaskflowStatistics.objects.create(
            instance_id=1, task_instance_id=1, create_time=old, atom_total=1, gateways_total=0, subprocess_total=0
        )
        node = TaskflowExecutedNodeStatistics.objects.create(
            instance_id=1, task_instance_id=1, instance_create_time=old, started_time=old
        )
        clear_statistics_info()
        self.assertTrue(ComponentExecuteData.objects.filter(pk=saved.pk).exists())
        self.assertFalse(TaskflowStatistics.objects.filter(pk=task.pk).exists())
        self.assertFalse(TaskflowExecutedNodeStatistics.objects.filter(pk=node.pk).exists())

    def test_routes_include_periodic_and_manual_tasks(self):
        routes = current_app.amqp.router
        for task in (
            tasks.taskflowinstance_post_save_statistics_task,
            tasks.tasktemplate_post_save_statistics_task,
            tasks.pipeline_archive_statistics_task,
            tasks.backfill_template_variable_statistics_task,
            migrate_schedule,
        ):
            with self.subTest(task=task.name):
                self.assertEqual(routes.route({}, task.name)["queue"].name, "analysis_statistics")
        for task in (tasks.backfill_template_variable_statistics_task, migrate_schedule):
            entry = current_app.conf.beat_schedule[task.name]
            self.assertEqual(routes.route(dict(entry["options"]), entry["task"])["queue"].name, "analysis_statistics")
        self.assertEqual(routes.route({}, tasks.report_execution_trace.name)["queue"].name, "task_execution_trace")
        self.assertNotIn("sweep_execution_traces", current_app.conf.beat_schedule)
        self.assertEqual(routes.route({}, "unrelated.task")["queue"].name, "default")

    def test_deployments_share_one_worker_for_both_queues(self):
        root = Path(settings.BASE_DIR)
        modules = yaml.safe_load((root / "app_desc.yaml").read_text())["modules"]
        pipeline = next(m for m in modules if m["name"] == "pipeline")["spec"]
        commands = {p["name"]: p["procCommand"] for p in pipeline["processes"]}
        self.assertNotIn("trace-worker", commands)
        monitored = next(
            item["value"] for item in pipeline["configuration"]["env"] if item["name"] == "CELERY_EXPORTER_QUEUE"
        )
        self.assertIn("pipeline_statistics_priority", monitored.split())
        stats = next(p for p in pipeline["processes"] if p["name"] == "stats-worker")
        self.assertEqual(stats["resQuotaPlan"], "4C2G")
        self.assertEqual(stats["replicas"], 2)
        self.assertIn(settings.ANALYSIS_STATISTICS_QUEUE, monitored.split())
        self.assertIn(settings.TASK_TRACE_QUEUE, monitored.split())
        supervisor = (root / "support-files/supervisord.conf").read_text()
        for command in (
            commands["stats-worker"],
            next(line for line in supervisor.splitlines() if " -Q analysis_statistics" in line),
        ):
            args = shlex.split(command)
            self.assertEqual(
                set(args[args.index("-Q") + 1].split(",")),
                {settings.ANALYSIS_STATISTICS_QUEUE, settings.TASK_TRACE_QUEUE},
            )
            self.assertIn("--prefetch-multiplier=1", args)
            self.assertGreater(int(args[args.index("-c") + 1]), 2)

    @override_settings(TASK_EXECUTION_TRACE_ENABLED=True)
    @patch.dict(
        "os.environ",
        {
            "CELERY_BROKER_URL": "memory://",
            "CELERY_BROKER_READ_URL": "memory://",
            "CELERY_BROKER_WRITE_URL": "memory://",
            "CELERY_RESULT_BACKEND": "cache+memory://",
        },
    )
    @patch.object(tasks, "_save_task_statistics")
    @patch("gcloud.analysis_statistics.tasks.TaskFlowInstance")
    @patch("gcloud.analysis_statistics.execution_trace.report")
    def test_two_slow_exports_leave_room_for_statistics(self, report, model, save_stat):
        # 真实线程 Worker 和内存 Broker，替换外部 I/O 以便精确控制两条慢导出。
        started = Barrier(3, timeout=10)
        release = Event()

        def slow_export(*args, **kwargs):
            started.wait()
            if not release.wait(timeout=10):
                raise TimeoutError("statistics did not run while exporting")

        report.side_effect = slow_export
        task = model.objects.get.return_value
        task.id = 3
        task.template_id = 7
        task.pipeline_instance.start_time = task.pipeline_instance.finish_time = None
        task.pipeline_instance.execution_data = {"activities": {}, "gateways": {}}
        suffix = uuid4().hex
        stats_queue = settings.ANALYSIS_STATISTICS_QUEUE + suffix
        trace_queue = settings.TASK_TRACE_QUEUE + suffix
        app = CeleryTestApp(
            broker="memory://",
            backend="cache+memory://",
            set_as_current=False,
            config={"worker_enable_remote_control": False, "broker_transport_options": {"polling_interval": 0.05}},
        )
        with setup_default_app(app), start_worker(
            app,
            pool="threads",
            concurrency=6,
            prefetch_multiplier=1,
            perform_ping_check=False,
            queues=[stats_queue, trace_queue],
            loglevel="ERROR",
        ), allow_join_result():
            export = app.tasks[tasks.report_execution_trace.name]
            save = app.tasks[tasks.taskflowinstance_post_save_statistics_task.name]
            running = [export.apply_async(args=[pk], queue=trace_queue) for pk in (1, 2)]
            try:
                started.wait()
                queued = [export.apply_async(args=[pk], queue=trace_queue) for pk in range(4, 44)]
                self.assertTrue(save.apply_async(args=[3, True], queue=stats_queue).get(timeout=5))
                save_stat.assert_called_once_with(task, created=True)
                for result in queued:
                    self.assertIsNone(result.get(timeout=5, interval=0.01))
                self.assertEqual(model.objects.select_related.call_count, 2)
                self.assertEqual(report.call_count, 2)
            finally:
                release.set()
            for result in running:
                result.get(timeout=5)

    def test_migration_admin_defaults_off_and_preserves_existing_switch(self):
        self.assertTrue(MigrateLog().migrate_switch)
        request = RequestFactory().get("/")
        model_admin = admin.site._registry[MigrateLog]
        form = model_admin.get_form(request)
        self.assertIs(form()["migrate_switch"].value(), False)
        unchecked = form(data={"migrate_num_once": 500})
        self.assertTrue(unchecked.is_valid(), unchecked.errors)
        self.assertFalse(unchecked.save().migrate_switch)
        checked = form(data={"migrate_num_once": 500, "migrate_switch": "on"})
        self.assertTrue(checked.is_valid(), checked.errors)
        log = checked.save()
        self.assertTrue(log.migrate_switch)
        edit_form = model_admin.get_form(request, obj=log)
        self.assertIs(edit_form(instance=log)["migrate_switch"].value(), True)

    def test_migration_requires_explicit_enable_and_finishes_empty_tables(self):
        with self.assertNumQueries(1):
            migrate_schedule()
        self.assertFalse(MigrateLog.objects.exists())
        log = MigrateLog.objects.create(pk=1, migrate_switch=False)
        with self.assertNumQueries(1):
            migrate_schedule()
        log.migrate_switch = True
        log.save()
        migrate_schedule()
        log.refresh_from_db()
        self.assertTrue(log.component_execute_data_finished)
        self.assertFalse(log.migrate_switch)

    @patch("gcloud.analysis_statistics.data_migrate.tasks.migrate_template", return_value=True)
    def test_running_migration_keeps_cursor_and_handles_sparse_keys(self, migrate):
        log = MigrateLog.objects.create(
            pk=1,
            migrate_switch=True,
            template_in_pipeline_start=500,
            template_in_pipeline_end=1000,
            template_in_pipeline_count=2,
        )
        for pk in (501, 1000):
            TemplateInPipeline.objects.create(
                pk=pk, template_id=str(pk), atom_total=1, subprocess_total=0, gateways_total=0
            )
        migrate_schedule()
        migrate.assert_called_once_with(500, 1000)
        log.refresh_from_db()
        self.assertTrue(log.migrate_switch)
        self.assertTrue(log.component_in_template_finished)
        migrate_schedule()
        migrate.assert_called_with(1000, 1500)
        log.refresh_from_db()
        self.assertFalse(log.migrate_switch)


@override_settings(TASK_EXECUTION_TRACE_ENABLED=True)
class TraceRetentionTest(TraceFixtures, TestCase):
    def candidates(self):
        config = {
            "V2_TASK_VALIDITY_DAY": 7,
            "CLEAN_EXPIRED_V2_TASK_BATCH_NUM": 1,
            "CLEAN_EXPIRED_V2_TASK_CREATE_METHODS": ["api"],
        }
        candidates = filter_clean_task_instances(config, tenant_id=self.project.tenant_id)
        return [row["id"] for row in candidates]

    def test_trace_does_not_delay_normal_cleanup(self):
        child = self.create_task("child", {}, child=True)
        self.create_task("other", {})
        TaskFlowRelation.objects.create(task_id=child.pk, root_task_id=self.task.pk, parent_task_id=self.task.pk)
        now = timezone.now()
        PipelineInstance.objects.update(create_time=now - timedelta(days=8), finish_time=now - timedelta(days=2))
        root = PipelineInstance.objects.filter(pk=self.task.pipeline_instance_id)
        root.update(finish_time=now)
        self.assertEqual(self.candidates(), [self.task.pk])
        with self.settings(TASK_EXECUTION_TRACE_ENABLED=False):
            self.assertEqual(self.candidates(), [self.task.pk])
