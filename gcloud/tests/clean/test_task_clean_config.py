import json
from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from pipeline.models import PipelineInstance

from gcloud.contrib.cleaner import tasks
from gcloud.core.models import Project, ProjectConfig
from gcloud.tests.analysis_statistics.test_execution_trace import TraceFixtures

RULE = {
    "ENABLE_CLEAN_EXPIRED_V2_TASK": True,
    "V2_TASK_VALIDITY_DAY": 200,
    "CLEAN_EXPIRED_V2_TASK_BATCH_NUM": 50,
    "CLEAN_EXPIRED_V2_TASK_CREATE_METHODS": ["periodic", "api"],
    "CLEAN_EXPIRED_V2_TASK_PROJECTS": [],
    "CLEAN_EXPIRED_V2_TASK_INSTANCE": False,
}
CONFIG = [{"tenant_id": "default", "settings": RULE}]


@override_settings(ENABLE_MULTI_TENANT_MODE=False, CLEAN_EXPIRED_V2_TASK_DATA_CONFIG=None, **RULE)
class TaskCleanConfigTest(SimpleTestCase):
    def configs(self):
        return tasks.get_tenant_configs("CLEAN_EXPIRED_V2_TASK_DATA_CONFIG")

    def test_legacy_only_for_single_tenant(self):
        self.assertEqual(self.configs(), CONFIG)
        with self.settings(ENABLE_MULTI_TENANT_MODE=True):
            self.assertEqual(self.configs(), [])
        with self.settings(ENABLE_CLEAN_EXPIRED_V2_TASK=False):
            self.assertEqual(self.configs(), [])

    def test_explicit_config_wins(self):
        for raw in (CONFIG, json.dumps(CONFIG)):
            with self.settings(CLEAN_EXPIRED_V2_TASK_DATA_CONFIG=raw, V2_TASK_VALIDITY_DAY=1):
                self.assertEqual(self.configs(), CONFIG)
        with self.settings(CLEAN_EXPIRED_V2_TASK_DATA_CONFIG="[]"):
            self.assertEqual(self.configs(), [])

    @patch("gcloud.contrib.cleaner.tasks.filter_clean_task_instances")
    def test_explicit_disable_does_not_inherit_legacy_enable(self, select):
        disabled = [{"tenant_id": "default", "settings": {"ENABLE_CLEAN_EXPIRED_V2_TASK": False}}]
        with self.settings(CLEAN_EXPIRED_V2_TASK_DATA_CONFIG=json.dumps(disabled)):
            tasks.clean_expired_v2_task_data()
        select.assert_not_called()

    def test_invalid_config_never_falls_back_or_partially_cleans(self):
        invalid = [
            "",
            "[",
            "{}",
            json.dumps(CONFIG * 2),
            json.dumps([{"settings": RULE}]),
            json.dumps([{"tenant_id": "default", "settings": "invalid"}]),
        ]
        for key, value in (
            ("V2_TASK_VALIDITY_DAY", 0),
            ("CLEAN_EXPIRED_V2_TASK_BATCH_NUM", None),
            ("CLEAN_EXPIRED_V2_TASK_CREATE_METHODS", "api"),
            ("CLEAN_EXPIRED_V2_TASK_PROJECTS", False),
            ("ENABLE_CLEAN_EXPIRED_V2_TASK", "false"),
            ("CLEAN_EXPIRED_V2_TASK_INSTANCE", "0"),
        ):
            invalid.append(json.dumps(CONFIG + [{"tenant_id": "other", "settings": {**RULE, key: value}}]))
        for raw in invalid:
            with self.subTest(raw=raw), self.settings(CLEAN_EXPIRED_V2_TASK_DATA_CONFIG=raw):
                with self.assertLogs(tasks.logger, level="ERROR"):
                    self.assertEqual(self.configs(), [])


@override_settings(ENABLE_MULTI_TENANT_MODE=True, CLEAN_EXPIRED_V2_TASK_DATA_CONFIG=json.dumps(CONFIG))
class TaskCleanScopeTest(TraceFixtures, TestCase):
    @patch("gcloud.contrib.cleaner.tasks._clean_task_batch")
    def test_cleaner_only_selects_expired_tasks_of_configured_tenant(self, clean):
        recent = self.create_task("recent", {})
        self.project = Project.objects.create(name="other", tenant_id="other")
        other = self.create_task("other", {})
        ProjectConfig.objects.create(project_id=self.project.pk, task_clean_configs={"create_methods": ["api"]})
        PipelineInstance.objects.exclude(pk=recent.pipeline_instance_id).update(
            create_time=timezone.now() - timedelta(days=201)
        )
        with patch("gcloud.contrib.cleaner.tasks.time.sleep"):
            tasks.clean_expired_v2_task_data()
        clean.assert_called_once_with([self.task.pipeline_instance.instance_id], [self.task.pk], RULE, "default")
        self.assertEqual([row["id"] for row in tasks.filter_clean_task_instances(RULE, "other")], [other.pk])

    def test_project_override_and_project_scope_are_preserved(self):
        PipelineInstance.objects.update(create_time=timezone.now() - timedelta(days=201))
        ProjectConfig.objects.create(project_id=self.project.pk, task_clean_configs={"create_methods": ["periodic"]})
        self.assertEqual(tasks.filter_clean_task_instances(RULE, "default"), [])
        self.task.create_method = "periodic"
        self.task.save(update_fields=["create_method"])
        scoped = {**RULE, "CLEAN_EXPIRED_V2_TASK_PROJECTS": [self.project.pk + 1]}
        self.assertEqual(tasks.filter_clean_task_instances(scoped, "default"), [])
        self.assertEqual([row["id"] for row in tasks.filter_clean_task_instances(RULE, "default")], [self.task.pk])
