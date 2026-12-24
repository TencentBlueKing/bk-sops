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

import copy

import factory
from django.conf import settings
from django.db.models import signals
from django.test import TestCase
from pipeline.models import PipelineTemplate, Snapshot
from pipeline.utils.uniqid import uniqid

from gcloud.core.models import Project
from gcloud.core.project import sync_projects_from_cmdb
from gcloud.core.tasks import cmdb_business_sync_shutdown_periodic_task
from gcloud.periodictask.exceptions import InvalidOperationException
from gcloud.periodictask.models import PeriodicTask, PipelinePeriodicTask
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.tests.mock import *  # noqa
from gcloud.tests.mock_settings import *  # noqa
from gcloud.utils.strings import django_celery_beat_cron_time_format_fit
from pipeline_web.wrapper import PipelineTemplateWebWrapper

WRAPPER_UNFOLD = "pipeline_web.wrapper.PipelineTemplateWebWrapper.unfold_subprocess"


class PeriodicTaskTestCase(TestCase):
    @patch(WRAPPER_UNFOLD, MagicMock())
    def create_a_task(self):
        return PeriodicTask.objects.create(
            name="test",
            template=self.template,
            cron={},
            pipeline_tree=self.pipeline_tree,
            creator=self.creator,
            project=self.project,
            template_version=self.template_version,
        )

    @factory.django.mute_signals(signals.pre_save, signals.post_save)
    def setUp(self):
        self.name = "test"
        self.task_template_name = "task_template_name"
        self.creator = "tester"
        self.extra_info = {"extra_info": "val"}
        self.pipeline_tree = {
            "constants": {
                "key_1": {"value": "val_1", "show_type": "show"},
                "key_2": {"value": "val_2", "show_type": "hide"},
            },
            "activities": {},
            "start_event": {
                "id": "id1",
                "name": "",
                "type": "EmptyStartEvent",
                "incoming": None,
                "outgoing": "flow_id1",
            },
            "end_event": {"id": "id2", "name": "", "type": "EmptyEndEvent", "incoming": "flow_id1", "outgoing": None},
            "gateways": {},
            "flows": {"flow_id1": {"id": "flow_id1", "source": "id1", "target": "id2"}},
        }
        self.project = Project.objects.create(name="test_project", time_zone="Asia/Shanghai", creator="test", desc="")
        self.invalid_project = Project.objects.create(
            name="invalid_project", time_zone="Asia/Shanghai", creator="test", desc=""
        )
        self.snapshot = Snapshot.objects.create_snapshot({})
        self.pipeline_template = PipelineTemplate.objects.create(
            template_id=uniqid(), name=self.task_template_name, creator=self.creator, snapshot=self.snapshot
        )
        self.template_version = "template_version"
        task_template = TaskTemplate(
            project=self.project,
            pipeline_template=self.pipeline_template,
        )
        task_template.save()
        self.template = task_template
        self.task = self.create_a_task()

    @factory.django.mute_signals(signals.post_delete)
    def tearDown(self):
        if self.task:
            self.task = self.task.delete()
        self.template = self.template.delete(real_delete=True)
        self.pipeline_template = self.pipeline_template.delete()
        self.snapshot = self.snapshot.delete()
        self.project = self.project.delete()

    @patch("gcloud.core.tasks.cache")
    def test_cmdb_shutdown_requires_explicit_archive(self, cache):
        cache.add.return_value = True
        self.project.from_cmdb = True
        self.project.bk_biz_id = 4
        self.project.save()
        beat = self.task.task.celery_task
        type(beat).objects.filter(pk=beat.pk).update(enabled=True)
        other = {"bk_biz_id": 3, "bk_biz_name": "other", "time_zone": "Asia/Shanghai"}
        current = dict(other, bk_biz_id=4, bk_biz_name=self.project.name)

        cases = [([other], True), ([other, current], True), ([dict(current, bk_data_status="disabled")], False)]
        for businesses, enabled in cases:
            with self.subTest(businesses=businesses), patch(
                CORE_PROJECT_GET_USER_BUSINESS_LIST, return_value=businesses
            ):
                sync_projects_from_cmdb("user", use_cache=False)
                cmdb_business_sync_shutdown_periodic_task.run()
                beat.refresh_from_db()
                self.assertEqual(beat.enabled, enabled)

    def test_create_task(self):
        self.assertIsInstance(self.task, PeriodicTask)
        self.assertIsInstance(self.task.task, PipelinePeriodicTask)
        self.assertEqual(self.task.template_id, self.template.id)
        self.assertEqual(self.task.project.id, self.project.id)

    def test_update_task(self):
        PeriodicTask.objects.update(
            instance=self.task,
            name="test",
            template=self.template,
            cron={"hour": "*/5"},
            pipeline_tree=self.pipeline_tree,
            editor=self.creator,
            project=self.project,
            template_version=f"new_{self.template_version}",
        )
        self.assertEqual(self.task.template_version, f"new_{self.template_version}")
        self.assertEqual(self.task.editor, self.creator)
        self.assertEqual(self.task.template_id, self.template.id)
        self.assertEqual(self.task.project.id, self.project.id)

    @patch(PIPELINE_TEMPLATE_WEB_WRAPPER_UNFOLD_SUBPROCESS, MagicMock())
    @patch(PERIODIC_TASK_PIPELINE_PERIODIC_TASK_CREATE_TASK, MagicMock())
    def test_create_pipeline_task(self):
        pipeline_tree = self.pipeline_tree
        PeriodicTask.objects.create_or_update_pipeline_task(
            project=self.project,
            template=self.template,
            name=self.name,
            cron={},
            pipeline_tree=pipeline_tree,
            creator=self.creator,
        )

        PipelineTemplateWebWrapper.unfold_subprocess.assert_called_once_with(pipeline_tree, self.template.__class__)

        PipelinePeriodicTask.objects.create_task.assert_called_once_with(
            name=self.name,
            template=self.template.pipeline_template,
            cron={},
            data=pipeline_tree,
            creator=self.creator,
            timezone=self.project.time_zone,
            extra_info={
                "project_id": self.project.id,
                "category": self.template.category,
                "template_id": self.template.pipeline_template.template_id,
                "template_source": "project",
                "template_num_id": self.template.id,
                "pipeline_formator": "pipeline_web.parser.format.format_web_data_to_pipeline",
                "engine_ver": 2,
            },
            spread=True,
            queue=settings.PERIODIC_TASK_QUEUE_NAME_V2,
            trigger_task="pipeline.contrib.periodic_task.tasks.bamboo_engine_periodic_task_start",
        )

    @patch(PIPELINE_TEMPLATE_WEB_WRAPPER_UNFOLD_SUBPROCESS, MagicMock())
    def test_update_pipeline_task(self):
        new_pipeline_tree = {**self.pipeline_tree, "new_tree_key": "new_tree"}
        pipeline_task = self.task.task
        PeriodicTask.objects.create_or_update_pipeline_task(
            project=self.project,
            template=self.template,
            name=self.name,
            cron={"hour": "*/5"},
            pipeline_tree=new_pipeline_tree,
            creator=self.creator,
            is_create=False,
            instance=pipeline_task,
        )

        PipelineTemplateWebWrapper.unfold_subprocess.assert_called_once_with(new_pipeline_tree, self.template.__class__)
        self.assertEqual(pipeline_task.snapshot.data, Snapshot.objects.create_snapshot(new_pipeline_tree).data)
        self.assertEqual(pipeline_task.cron, "* */5 * * * (m/h/dM/MY/d) Asia/Shanghai")

    @patch(PIPELINE_TEMPLATE_WEB_WRAPPER_UNFOLD_SUBPROCESS, MagicMock())
    @patch(PERIODIC_TASK_PIPELINE_PERIODIC_TASK_CREATE_TASK, MagicMock())
    def test_create_pipeline_task__raise_invalid_operation(self):
        self.assertRaises(
            InvalidOperationException,
            PeriodicTask.objects.create_or_update_pipeline_task,
            project=self.invalid_project,
            template=self.template,
            name=self.name,
            cron={},
            pipeline_tree=self.pipeline_tree,
            creator=self.creator,
        )

        PipelineTemplateWebWrapper.unfold_subprocess.assert_not_called()

        PipelinePeriodicTask.objects.create_task.assert_not_called()

    def test_enabled(self):
        self.assertEqual(self.task.enabled, self.task.task.enabled)

    def test_name(self):
        self.assertEqual(self.task.name, self.task.task.name)

    def test_cron(self):
        self.assertEqual(self.task.cron, django_celery_beat_cron_time_format_fit(self.task.task.cron))

    def test_total_run_count(self):
        self.assertEqual(self.task.total_run_count, self.task.task.total_run_count)

    def test_last_run_at(self):
        self.assertEqual(self.task.last_run_at, self.task.task.last_run_at)

    def test_creator(self):
        self.assertEqual(self.task.creator, self.task.task.creator)

    def test_pipeline_tree(self):
        self.assertEqual(self.task.pipeline_tree, self.task.task.execution_data)

    def test_form(self):
        self.assertEqual(self.task.form, self.task.task.form)

    def test_task_template_name(self):
        self.assertEqual(self.task.task_template_name, self.template.name)

    @patch(TASKTEMPLATE_GET, MagicMock(side_effect=TaskTemplate.DoesNotExist))
    def test_task_template_name__task_does_not_exist(self):
        self.assertEqual(self.task.task_template_name, "")

    def test_set_enabled(self):
        self.task.set_enabled(True)
        self.assertTrue(self.task.enabled)
        self.assertTrue(self.task.task.enabled)
        self.task.set_enabled(False)
        self.assertFalse(self.task.enabled)
        self.assertFalse(self.task.task.enabled)

    @factory.django.mute_signals(signals.post_delete)
    def test_delete(self):
        pipeline_periodic_task_id = self.task.task.id
        self.task = self.task.delete()
        self.assertRaises(
            PipelinePeriodicTask.DoesNotExist, PipelinePeriodicTask.objects.get, id=pipeline_periodic_task_id
        )

    def test_modify_constants(self):
        expect_constants = copy.deepcopy(self.task.task.execution_data["constants"])
        expect_constants["key_1"]["value"] = "val_3"
        new_constants = self.task.modify_constants({"key_1": "val_3"})
        self.assertEqual(self.task.task.execution_data["constants"], expect_constants)
        self.assertEqual(new_constants, expect_constants)
