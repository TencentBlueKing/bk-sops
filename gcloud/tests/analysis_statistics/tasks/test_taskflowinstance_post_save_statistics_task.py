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

from datetime import timedelta
from unittest.mock import call, patch

from django.db import OperationalError, connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from pipeline.models import PipelineInstance, PipelineTemplate, Snapshot

from gcloud.analysis_statistics import tasks
from gcloud.analysis_statistics.models import TaskflowExecutedNodeStatistics, TaskflowStatistics
from gcloud.core.models import Project
from gcloud.taskflow3.models import TaskFlowInstance
from gcloud.tasktmpl3.models import TaskTemplate


@override_settings(TASK_EXECUTION_TRACE_ENABLED=False)
class TestTaskflowinstancePostSaveStatistics(TestCase):
    def setUp(self):
        project = Project.objects.create(name="test", bk_biz_id=2)
        snapshot = Snapshot.objects.create_snapshot({"activities": {}, "gateways": {}})
        template = PipelineTemplate.objects.create(template_id="tpl", snapshot=snapshot)
        task_template = TaskTemplate.objects.create(project=project, pipeline_template=template)
        self.pipeline = PipelineInstance.objects.create(
            instance_id="root", template=template, execution_snapshot=snapshot
        )
        self.task = TaskFlowInstance.objects.create(
            project=project, pipeline_instance=self.pipeline, template_id=task_template.id, engine_ver=2
        )
        self.stats = TaskflowStatistics.objects.filter(task_instance_id=self.task.pk)
        self.end = timezone.now().replace(microsecond=0)

    def archive(self):
        PipelineInstance.objects.filter(pk=self.pipeline.pk).update(
            start_time=self.end - timedelta(seconds=5), finish_time=self.end, is_started=True, is_finished=True
        )
        status = {"result": True, "data": {"children": {}}}
        with patch.object(tasks.TaskCommandDispatcher, "get_task_status", return_value=status):
            return tasks.pipeline_archive_statistics_task("root")

    def test_duplicate_create_and_update(self):
        for created in (True, True, False):
            self.assertTrue(tasks.taskflowinstance_post_save_statistics_task(self.task.pk, created))
        self.assertEqual(self.stats.count(), 1)
        self.assertTrue(self.archive())
        self.assertEqual(self.stats.get().elapsed_time, 5)

    def test_archive_finishes_while_create_is_parsing_snapshot(self):
        # 归档先落库，再恢复已读取旧状态的创建任务。
        count = tasks.count_pipeline_tree_nodes

        def interleave(tree):
            with patch.object(tasks, "count_pipeline_tree_nodes", count):
                self.assertTrue(self.archive())
                self.assertEqual(self.stats.get().finish_time, self.end)
            return count(tree)

        with patch.object(tasks, "count_pipeline_tree_nodes", side_effect=interleave):
            self.assertTrue(tasks.taskflowinstance_post_save_statistics_task(self.task.pk, True))
        self.assertEqual(self.stats.get().finish_time, self.end)
        self.assertEqual(self.stats.get().elapsed_time, 5)

    def test_first_archive_skips_delete_and_replay_replaces_nodes(self):
        nodes = TaskflowExecutedNodeStatistics.objects.filter(instance_id=self.pipeline.pk)

        def component(name):
            return TaskflowExecutedNodeStatistics(
                task_instance_id=self.task.pk,
                instance_id=self.pipeline.pk,
                node_id=name,
                instance_create_time=self.end,
                started_time=self.end,
            )

        with CaptureQueriesContext(connection) as queries:
            tasks._replace_node_statistics(self.task, [component("first")])
        self.assertFalse(any(q["sql"].startswith("DELETE") for q in queries))
        tasks._replace_node_statistics(self.task, [component("second")])
        self.assertEqual(nodes.get().node_id, "second")
        tasks._replace_node_statistics(self.task, [])
        self.assertFalse(nodes.exists())

    @patch.object(tasks.time, "sleep")
    def test_retry_only_node_write(self, sleep):
        errors = [OperationalError(1213, "deadlock"), OperationalError(1205, "timeout"), []]
        with patch.object(
            TaskflowExecutedNodeStatistics.objects, "bulk_create", side_effect=errors
        ) as write, patch.object(tasks, "_save_task_statistics") as save, patch.object(
            tasks.random, "uniform", return_value=0
        ):
            self.assertTrue(self.archive())
        save.assert_called_once()
        self.assertEqual(write.call_count, 3)
        self.assertEqual(sleep.call_args_list, [call(1), call(3)])

    @patch.object(tasks.time, "sleep")
    def test_retry_limit_and_unrelated_errors(self, sleep):
        for code, attempts in ((1213, 4), (1054, 1)):
            sleep.reset_mock()
            with patch.object(
                TaskflowExecutedNodeStatistics.objects, "bulk_create", side_effect=OperationalError(code, "failed")
            ) as write:
                self.assertFalse(self.archive())
            self.assertEqual(write.call_count, attempts)
            self.assertEqual(sleep.call_count, attempts - 1)

    def test_failed_replacement_preserves_previous_nodes(self):
        node = TaskflowExecutedNodeStatistics.objects.create(
            task_instance_id=self.task.pk,
            instance_id=self.pipeline.pk,
            instance_create_time=self.end,
            started_time=self.end,
        )
        with patch.object(TaskflowExecutedNodeStatistics.objects, "bulk_create", side_effect=ValueError("write")):
            self.assertFalse(self.archive())
        self.assertTrue(TaskflowExecutedNodeStatistics.objects.filter(pk=node.pk).exists())
