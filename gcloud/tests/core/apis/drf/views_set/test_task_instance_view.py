# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community
Edition) available.
Copyright (C) 2017-2022 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at
http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
import datetime
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import factory
from bamboo_engine import states
from django.conf import settings
from django.db import connection
from django.db.models import signals
from django.test import SimpleTestCase
from django_test_toolkit.mixins.account import SuperUserMixin
from django_test_toolkit.mixins.blueking import LoginExemptMixin, StandardResponseAssertionMixin
from django_test_toolkit.mixins.drf import DrfPermissionExemptMixin
from django_test_toolkit.testcases import ToolkitApiTestCase
from fakeredis import FakeRedis
from pipeline.eri.models import State
from pipeline.models import PipelineInstance, PipelineTemplate, Snapshot

from gcloud.core.apis.drf.permission import IamPermission
from gcloud.core.apis.drf.viewsets.base import GcloudCommonMixin
from gcloud.core.apis.drf.viewsets.taskflow import (
    TaskFlowInstancePermission,
    TaskFlowInstanceViewSet,
    TaskFLowStatusFilterHandler,
)
from gcloud.core.models import Project, ProjectConfig
from gcloud.iam_auth import IAMMeta
from gcloud.taskflow3.domains import task_count
from gcloud.taskflow3.models import TaskFlowInstance
from gcloud.tests.utils.login import mock_session_tenant


class TestTaskCreatorPermission(SimpleTestCase):
    def test_creator_object_permission_is_delegated_to_central_service(self):
        request = SimpleNamespace(user=SimpleNamespace(username="creator"))
        task = SimpleNamespace(creator="creator")
        view = SimpleNamespace()

        with patch.object(IamPermission, "has_object_permission", return_value=True) as parent_check:
            self.assertTrue(TaskFlowInstancePermission().has_object_permission(request, view, task))
        parent_check.assert_called_once_with(request, view, task)

    def test_non_creator_object_permission_uses_iam(self):
        request = SimpleNamespace(user=SimpleNamespace(username="other"))
        task = SimpleNamespace(creator="creator")

        with patch.object(IamPermission, "has_object_permission", return_value=False) as parent_check:
            self.assertFalse(TaskFlowInstancePermission().has_object_permission(request, SimpleNamespace(), task))
        parent_check.assert_called_once()

    def test_task_action_injection_is_delegated_to_central_service(self):
        request = SimpleNamespace(user=SimpleNamespace(username="creator", tenant_id="system"))
        task = SimpleNamespace(id=1, creator="creator")
        data = [{"id": 1, "auth_actions": [IAMMeta.TASK_VIEW_ACTION]}]

        with patch.object(GcloudCommonMixin, "injection_auth_actions", return_value=data) as parent_injection:
            result = TaskFlowInstanceViewSet().injection_auth_actions(request, data, [task])

        self.assertEqual(result, data)
        parent_injection.assert_called_once_with(request, data, [task])


class TestTaskTemplateRelatedPermission(SimpleTestCase):
    def test_common_flow_permission_uses_project_filter_parameter(self):
        request = SimpleNamespace(
            user=SimpleNamespace(username="tester", tenant_id="system"),
            query_params={"project__id": "42"},
        )
        data = [{"template_id": "7", "template_source": "common", "auth_actions": []}]
        common_actions = {
            "7": {
                IAMMeta.COMMON_FLOW_CREATE_TASK_ACTION: True,
                IAMMeta.PROJECT_COMMON_CREATE_TASK_ACTION: True,
                IAMMeta.PROJECT_VIEW_ACTION: True,
            }
        }

        with patch("gcloud.core.apis.drf.viewsets.taskflow.get_flow_allowed_actions_for_user", return_value={}), patch(
            "gcloud.core.apis.drf.viewsets.taskflow.get_common_flow_allowed_actions_for_user_and_project",
            return_value=common_actions,
        ) as common_permission, patch(
            "gcloud.core.apis.drf.viewsets.taskflow.TaskTemplate.objects.filter"
        ) as task_template_filter, patch(
            "gcloud.core.apis.drf.viewsets.taskflow.CommonTemplate.objects.for_task_history"
        ) as common_template_filter:
            task_template_filter.return_value.values.return_value = []
            common_template_filter.return_value.filter.return_value.values.return_value = [
                {"id": 7, "pipeline_template__name": "common flow", "is_deleted": False}
            ]

            TaskFlowInstanceViewSet._inject_template_related_info(request, data)

        common_template_filter.assert_called_once_with("system")
        self.assertEqual(common_permission.call_args.args[3], "42")
        self.assertIn(IAMMeta.COMMON_FLOW_CREATE_TASK_ACTION, data[0]["auth_actions"])
        self.assertIn(IAMMeta.PROJECT_COMMON_CREATE_TASK_ACTION, data[0]["auth_actions"])
        self.assertIn(IAMMeta.PROJECT_VIEW_ACTION, data[0]["auth_actions"])


class TestTaskInstanceView(
    ToolkitApiTestCase,
    SuperUserMixin,
    LoginExemptMixin,
    DrfPermissionExemptMixin,
    StandardResponseAssertionMixin,
):
    @factory.django.mute_signals(signals.pre_save, signals.post_save)
    def setUp(self):
        super(TestTaskInstanceView, self).setUp()
        # 多租户模式下用户租户默认为空串，会导致 project__tenant_id 过滤掉全部测试数据，
        # 这里显式把测试用户与测试数据统一到 default 租户
        self.superuser.tenant_id = "default"
        self.superuser.save(update_fields=["tenant_id"])
        mock_session_tenant(self, self.superuser)
        self.iam_instances_patcher = patch(
            "gcloud.core.apis.drf.viewsets.utils.IAMMixin.iam_get_instances_auth_actions", return_value=None
        )
        self.flow_actions_patcher = patch(
            "gcloud.core.apis.drf.viewsets.taskflow.get_flow_allowed_actions_for_user", return_value={}
        )
        self.common_flow_actions_patcher = patch(
            "gcloud.core.apis.drf.viewsets.taskflow.get_common_flow_allowed_actions_for_user_and_project",
            return_value={},
        )
        self.iam_permission_patcher = patch(
            "gcloud.core.apis.drf.viewsets.taskflow.TaskFlowInstancePermission.has_permission", return_value=True
        )
        self.iam_instances_patcher.start()
        self.flow_actions_patcher.start()
        self.common_flow_actions_patcher.start()
        self.iam_permission_patcher.start()
        self.addCleanup(self.iam_instances_patcher.stop)
        self.addCleanup(self.flow_actions_patcher.stop)
        self.addCleanup(self.common_flow_actions_patcher.stop)
        self.addCleanup(self.iam_permission_patcher.stop)
        self.node_id = "node_id"
        self.root_id = "root_id"
        self.test_snapshot = Snapshot.objects.create_snapshot({})
        self.pipeline_template = PipelineTemplate.objects.create(
            template_id="template_id", creator="creator", snapshot=self.test_snapshot
        )
        self.pipeline_instance = PipelineInstance.objects.create(
            instance_id=self.root_id,
            creator="creator",
            snapshot=self.test_snapshot,
            template=self.pipeline_template,
            is_finished=False,
            is_started=True,
            is_revoked=False,
            start_time=datetime.datetime.now(),
        )
        self.test_project = Project.objects.create(
            name="proj",
            creator="creator",
        )

        self.task_url = "/api/v3/taskflow/"

        self.state = State.objects.create(
            node_id=self.node_id, root_id=self.root_id, name=states.RUNNING, version="version"
        )

        self.taskflow_instance = TaskFlowInstance.objects.create(
            project=self.test_project,
            pipeline_instance=self.pipeline_instance,
            template_id=self.pipeline_template.id,
            engine_ver=2,
        )

    def test_task_count_tabs_match_original_filters(self):
        project_id = self.test_project.id
        url = self.task_url + "task_count/"
        params = {
            "project__id": project_id,
            "is_child_taskflow": "false",
            "limit": 15,
            "offset": 0,
            "count_mode": "total",
        }
        tasks = [
            TaskFlowInstance(project_id=project_id, pipeline_instance=self.pipeline_instance, **attrs)
            for attrs in [
                {"create_method": "api"},
                {"create_method": "periodic"},
                {"create_method": "app_maker"},
                {"create_method": "mcp"},
                {"is_child_taskflow": True},
                {"is_deleted": True},
            ]
        ]
        tasks.append(TaskFlowInstance(pipeline_instance=self.pipeline_instance))
        tasks.append(TaskFlowInstance(project_id=project_id))
        TaskFlowInstance.objects.bulk_create(tasks)
        redis = FakeRedis()

        def count(expected, **extra):
            response = self.client.get(url, {**params, **extra})
            self.assertTrue(response.data["result"])
            self.assertEqual(response.data["data"]["count"], expected)

        # 在 SQLite 上执行相同的参数化聚合 SQL，MySQL 优化提示会被当作注释。
        with self.settings(redis_inst=redis), patch.object(
            task_count, "_aggregate", wraps=task_count._aggregate
        ) as aggregate, patch.object(
            redis, "eval", side_effect=lambda _, n, key, token, v, ttl: redis.set(key, v, ex=ttl)
        ):
            with patch.object(connection, "vendor", "mysql"):
                count(1, create_method="app")
                count(5, offset=15, limit=30)
                count(1, create_method="periodic")
                count(1, create_method="api")
                count(0, create_method="clocked")
                count(1, create_method="app_maker")
                count(0, create_method="app", id=self.taskflow_instance.id + 1)
                count(1, is_child_taskflow="true")
                self.assertEqual(aggregate.call_count, 1)
                PipelineInstance.objects.filter(pk=self.pipeline_instance.pk).update(is_expired=True)
                redis.flushdb()
                count(0)
                self.assertEqual(aggregate.call_count, 2)

    def test_task_count_respects_project_date_setting_and_fallback(self):
        project_id = self.test_project.id
        PipelineInstance.objects.filter(pk=self.pipeline_instance.pk).update(
            create_time=datetime.datetime.now() - timedelta(days=settings.TASK_LIST_STATUS_FILTER_DAYS + 1)
        )
        params = {
            "project__id": project_id,
            "is_child_taskflow": "false",
            "create_method": "app",
            "count_mode": "preview",
        }
        url = self.task_url + "task_count/"
        with self.settings(redis_inst=FakeRedis()):
            self.assertEqual(self.client.get(url, params).data["data"], {"count": 0})
            ProjectConfig.objects.create(project_id=project_id, custom_display_configs={"task_list_filter_days": False})
            self.assertEqual(self.client.get(url, params).data["data"], {"count": 1})
            self.assertEqual(self.client.get(url, {**params, "create_method": "api"}).data["data"], {"count": 0})

    def test_preview_uses_live_rows_across_page_boundaries_without_redis(self):
        pid = self.test_project.pk
        url = self.task_url + "task_count/"
        params = {"project__id": pid, "is_child_taskflow": "false", "limit": 15, "count_mode": "preview"}

        def preview(**extra):
            return self.client.get(url, {**params, **extra}).data["data"]

        def task(**attrs):
            return TaskFlowInstance(project_id=pid, pipeline_instance=self.pipeline_instance, **attrs)

        redis = FakeRedis()
        with self.settings(redis_inst=redis), patch.object(redis, "get", side_effect=AssertionError), patch.object(
            redis, "pipeline", side_effect=AssertionError
        ), self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(preview(create_method="clocked"), {"count": 0})
            TaskFlowInstance.objects.bulk_create([task() for _ in range(14)])
            self.assertEqual(preview(), {"count": 15})
            api = task(create_method="api")
            api.save()
            self.assertEqual(preview(), {"count": 16})
            self.assertEqual(preview(create_method="api"), {"count": 1})
            TaskFlowInstance.objects.bulk_create([task() for _ in range(59)] + [task(is_child_taskflow=True)])
            self.assertEqual(preview(), {"count": 75})
            task().save()
            self.assertEqual(preview(), {"minimum": 76})
            self.assertEqual(preview(offset=30), {"minimum": 76})
            self.assertEqual(preview(limit=100), {"count": 76})
            self.assertEqual(preview(create_method="app"), {"count": 75})
            self.assertEqual(preview(id=api.id), {"count": 1})
            self.assertEqual(preview(count_mode=""), {"count": 76})
            api.is_deleted = True
            api.save()
            self.assertEqual(preview(), {"count": 75})
        self.assertEqual(redis.keys(), [])

    def test_preview_caps_limit_and_legacy_caller_gets_complete_count(self):
        pid = self.test_project.pk
        url = self.task_url + "task_count/"
        params = {"project__id": pid, "is_child_taskflow": "false", "limit": 10000}
        TaskFlowInstance.objects.bulk_create(
            [TaskFlowInstance(project_id=pid, pipeline_instance=self.pipeline_instance) for _ in range(501)]
        )
        self.assertEqual(self.client.get(url, params).data["data"], {"count": 502})
        self.assertEqual(self.client.get(url, {**params, "count_mode": "preview"}).data["data"], {"minimum": 501})

    def test_filter_failed_task_list(self):
        query_params = {
            "pipeline_instance__is_started": True,
            "pipeline_instance__is_finished": False,
            "pipeline_instance__is_revoked": False,
            "project__id": self.test_project.id,
            "task_instance_status": "failed",
        }

        # 状态筛选仅支持 v2 引擎任务，v1 引擎任务会被静默过滤，不计入结果
        self.taskflow_instance.engine_ver = 1
        self.taskflow_instance.save()

        resp = self.client.get(path=self.task_url, data=query_params)
        self.assertTrue(resp.data["result"])
        self.assertEqual(resp.data["data"]["count"], 0)

        # v2 引擎但不存在失败状态时返回空
        self.taskflow_instance.engine_ver = 2
        self.taskflow_instance.save()

        resp = self.client.get(path=self.task_url, data=query_params)
        self.assertTrue(resp.data["result"])
        self.assertEqual(resp.data["data"]["count"], 0)

        # v2 引擎且存在失败状态时返回该任务
        self.state.name = states.FAILED
        self.state.save()

        resp = self.client.get(path=self.task_url, data=query_params)
        self.assertTrue(resp.data["result"])
        self.assertEqual(resp.data["data"]["count"], 1)

    def test_filter_pause_task_list(self):
        query_params = {
            "pipeline_instance__is_started": True,
            "pipeline_instance__is_finished": False,
            "pipeline_instance__is_revoked": False,
            "project__id": self.test_project.id,
            "task_instance_status": "pause",
        }

        resp = self.client.get(path=self.task_url, data=query_params)
        self.assertTrue(resp.data["result"])
        self.assertEqual(resp.data["data"]["count"], 0)

        self.state.node_id = self.root_id
        self.state.name = states.SUSPENDED
        self.state.save()

        resp = self.client.get(path=self.task_url, data=query_params)
        self.assertTrue(resp.data["result"])
        self.assertEqual(resp.data["data"]["count"], 1)

    def test_filter_running_task_list(self):
        query_params = {
            "pipeline_instance__is_started": True,
            "pipeline_instance__is_finished": False,
            "pipeline_instance__is_revoked": False,
            "project__id": self.test_project.id,
            "task_instance_status": "running",
        }

        # 运行态筛选会通过线程池并发调用引擎查询任务状态(batch_call)，该路径依赖真实引擎，
        # 且在 sqlite 测试库下并发访问会触发 "database table is locked"，这里 mock 掉待处理任务查询，
        # 聚焦验证“运行中任务被正确返回”的筛选逻辑
        with patch.object(TaskFLowStatusFilterHandler, "_fetch_pending_process_taskflow_ids", return_value=[]):
            resp = self.client.get(path=self.task_url, data=query_params)
        self.assertTrue(resp.data["result"])
        self.assertEqual(resp.data["data"]["count"], 1)

    def test_task_name_search_without_count_uses_ignore_primary_index_hint(self):
        query_params = {
            "project__id": self.test_project.id,
            "pipeline_instance__name__icontains": "tlogd",
            "is_child_taskflow": False,
            "without_count": True,
            "limit": 15,
            "offset": 0,
        }

        with patch.object(
            TaskFlowInstance.objects, "fetch_task_list_page_ignore_primary_index", return_value=[]
        ) as mock_fetch:
            resp = self.client.get(path=self.task_url, data=query_params)

        self.assertTrue(resp.data["result"])
        mock_fetch.assert_called_once()
        self.assertEqual(mock_fetch.call_args[1]["limit"], 15)
        self.assertEqual(mock_fetch.call_args[1]["offset"], 0)

    def test_unstarted_task_list_without_count_uses_two_phase_query(self):
        query_params = {
            "project__id": self.test_project.id,
            "pipeline_instance__is_started": False,
            "is_child_taskflow": False,
            "without_count": True,
            "limit": 15,
            "offset": 0,
        }

        with patch.object(
            TaskFlowInstance.objects,
            "fetch_unstarted_task_list_page_two_phase",
            return_value=[],
            create=True,
        ) as mock_two_phase:
            with patch.object(
                TaskFlowInstance.objects, "fetch_task_list_page_ignore_primary_index", return_value=[]
            ) as mock_ignore_primary:
                resp = self.client.get(path=self.task_url, data=query_params)

        self.assertTrue(resp.data["result"])
        mock_two_phase.assert_called_once()
        self.assertEqual(mock_two_phase.call_args[1]["limit"], 15)
        self.assertEqual(mock_two_phase.call_args[1]["offset"], 0)
        mock_ignore_primary.assert_not_called()

    def test_two_phase_unstarted_task_list_guard_accepts_explicit_false_values(self):
        view = TaskFlowInstanceViewSet()

        for false_value in (False, "false", "0"):
            request = SimpleNamespace(
                query_params={
                    "project__id": "1",
                    "pipeline_instance__is_started": false_value,
                    "is_child_taskflow": false_value,
                    "without_count": True,
                    "limit": 15,
                    "offset": 0,
                }
            )
            with self.subTest(false_value=false_value):
                self.assertTrue(view._should_use_two_phase_unstarted_task_list(request))

    def test_two_phase_unstarted_task_list_guard_rejects_unaffected_queries(self):
        view = TaskFlowInstanceViewSet()
        unaffected_query_params = [
            {
                "project__id": "1",
                "pipeline_instance__is_started": "true",
                "is_child_taskflow": "false",
                "without_count": True,
            },
            {"project__id": "1", "is_child_taskflow": "false", "without_count": True},
            {
                "project__id": "1",
                "pipeline_instance__is_started": "false",
                "is_child_taskflow": "false",
                "order_by": "-pipeline_instance__create_time",
                "without_count": True,
            },
            {
                "project__id": "1",
                "pipeline_instance__is_started": "false",
                "is_child_taskflow": "false",
                "pipeline_instance__name__icontains": "demo",
                "without_count": True,
            },
            {
                "project__id": "1",
                "pipeline_instance__is_started": "false",
                "is_child_taskflow": "false",
                "creator_or_executor": "user",
                "without_count": True,
            },
            {
                "project__id": "1",
                "pipeline_instance__is_started": "false",
                "is_child_taskflow": "false",
                "task_instance_status": "failed",
                "without_count": True,
            },
            {
                "project__id": "1",
                "pipeline_instance__is_started": "false",
                "is_child_taskflow": "false",
                "id": "147883347",
                "without_count": True,
            },
            {
                "project__id": "1",
                "pipeline_instance__is_started": "false",
                "is_child_taskflow": "true",
                "without_count": True,
            },
            {
                "project__id": "1",
                "pipeline_instance__is_started": "false",
                "is_child_taskflow": "false",
            },
            # 附加筛选条件下 MySQL 往往有更优计划，白名单之外的参数一律不进入两阶段查询
            {
                "project__id": "1",
                "pipeline_instance__is_started": "false",
                "is_child_taskflow": "false",
                "pipeline_instance__create_time__gte": "2026-08-01 00:00:00",
                "without_count": True,
            },
            {
                "project__id": "1",
                "pipeline_instance__is_started": "false",
                "is_child_taskflow": "false",
                "pipeline_instance__start_time__lte": "2026-08-01 00:00:00",
                "without_count": True,
            },
            {
                "project__id": "1",
                "pipeline_instance__is_started": "false",
                "is_child_taskflow": "false",
                "template_id": "10058",
                "without_count": True,
            },
            {
                "project__id": "1",
                "pipeline_instance__is_started": "false",
                "is_child_taskflow": "false",
                "create_method": "app",
                "without_count": True,
            },
            {
                "project__id": "1",
                "pipeline_instance__is_started": "false",
                "is_child_taskflow": "false",
                "pipeline_instance__creator__contains": "someone",
                "without_count": True,
            },
        ]

        for query_params in unaffected_query_params:
            with self.subTest(query_params=query_params):
                request = SimpleNamespace(query_params=query_params)
                self.assertFalse(view._should_use_two_phase_unstarted_task_list(request))

    @factory.django.mute_signals(signals.pre_save, signals.post_save)
    def test_two_phase_unstarted_task_list_preserves_response_order_and_fields(self):
        unstarted_tasks = []
        for index in range(3):
            pipeline_instance = PipelineInstance.objects.create(
                instance_id="unstarted_root_{}".format(index),
                creator="creator",
                snapshot=self.test_snapshot,
                template=self.pipeline_template,
                is_finished=False,
                is_started=False,
                is_revoked=False,
            )
            unstarted_tasks.append(
                TaskFlowInstance.objects.create(
                    project=self.test_project,
                    pipeline_instance=pipeline_instance,
                    template_id=self.pipeline_template.id,
                    engine_ver=2,
                )
            )

        expected_tasks = list(reversed(unstarted_tasks))
        query_params = {
            "project__id": self.test_project.id,
            "pipeline_instance__is_started": False,
            "is_child_taskflow": False,
            "without_count": True,
            "limit": 15,
            "offset": 0,
        }

        with patch.object(
            TaskFlowInstance.objects,
            "fetch_unstarted_task_list_page_two_phase",
            return_value=expected_tasks,
        ) as mock_two_phase:
            resp = self.client.get(path=self.task_url, data=query_params)

        self.assertTrue(resp.data["result"])
        self.assertEqual(resp.data["data"]["count"], -1)
        results = resp.data["data"]["results"]
        self.assertEqual([item["id"] for item in results], [task.id for task in expected_tasks])
        self.assertTrue(all(item["is_started"] is False for item in results))
        self.assertTrue(all(item["project"]["id"] == self.test_project.id for item in results))
        mock_two_phase.assert_called_once()

    def test_started_task_list_without_count_does_not_use_two_phase_query(self):
        query_params = {
            "project__id": self.test_project.id,
            "pipeline_instance__is_started": True,
            "is_child_taskflow": False,
            "without_count": True,
            "limit": 15,
            "offset": 0,
        }

        with patch.object(
            TaskFlowInstance.objects, "fetch_unstarted_task_list_page_two_phase", return_value=[]
        ) as mock_two_phase:
            resp = self.client.get(path=self.task_url, data=query_params)

        self.assertTrue(resp.data["result"])
        self.assertEqual([item["id"] for item in resp.data["data"]["results"]], [self.taskflow_instance.id])
        mock_two_phase.assert_not_called()

    def test_task_id_search_without_count_does_not_use_two_phase_query(self):
        self.pipeline_instance.is_started = False
        self.pipeline_instance.save()
        query_params = {
            "id": self.taskflow_instance.id,
            "project__id": self.test_project.id,
            "pipeline_instance__is_started": False,
            "is_child_taskflow": False,
            "without_count": True,
            "limit": 15,
            "offset": 0,
        }

        with patch.object(
            TaskFlowInstance.objects, "fetch_unstarted_task_list_page_two_phase", return_value=[]
        ) as mock_two_phase:
            resp = self.client.get(path=self.task_url, data=query_params)

        self.assertTrue(resp.data["result"])
        self.assertEqual([item["id"] for item in resp.data["data"]["results"]], [self.taskflow_instance.id])
        mock_two_phase.assert_not_called()

    def test_task_list_filter_days_disabled(self):
        """测试当项目配置了 task_list_filter_days 为 False 时，跳过日期过滤"""
        # 创建一个超过过滤天数的旧任务
        old_days = getattr(settings, "TASK_LIST_STATUS_FILTER_DAYS", 180) + 10
        old_create_time = datetime.datetime.now() - timedelta(days=old_days)
        old_start_time = datetime.datetime.now() - timedelta(days=old_days)

        old_root_id = "old_root_id"
        old_pipeline_instance = PipelineInstance.objects.create(
            instance_id=old_root_id,
            creator="creator",
            snapshot=self.test_snapshot,
            template=self.pipeline_template,
            is_finished=False,
            is_started=True,
            is_revoked=False,
        )
        # 更新创建时间和开始时间，使其超过过滤天数
        PipelineInstance.objects.filter(instance_id=old_root_id).update(
            create_time=old_create_time, start_time=old_start_time
        )
        old_pipeline_instance.refresh_from_db()

        old_taskflow_instance = TaskFlowInstance.objects.create(
            project=self.test_project,
            pipeline_instance=old_pipeline_instance,
            template_id=self.pipeline_template.id,
            engine_ver=2,
        )

        # 测试1: 没有配置 custom_display_configs 时，应该过滤掉旧任务
        query_params = {"project__id": self.test_project.id}
        resp = self.client.get(path=self.task_url, data=query_params)
        self.assertTrue(resp.data["result"])
        # 旧任务应该被过滤掉，只返回新任务
        task_ids = [task["id"] for task in resp.data["data"]["results"]]
        self.assertNotIn(old_taskflow_instance.id, task_ids)

        # 测试2: 配置了 task_list_filter_days 为 False 时，应该包含旧任务
        ProjectConfig.objects.create(
            project_id=self.test_project.id,
            custom_display_configs={"task_list_filter_days": False},
        )
        resp = self.client.get(path=self.task_url, data=query_params)
        self.assertTrue(resp.data["result"])
        # 旧任务应该被包含
        task_ids = [task["id"] for task in resp.data["data"]["results"]]
        self.assertIn(old_taskflow_instance.id, task_ids)

        # 测试3: 配置了 task_list_filter_days 为 True 时，应该过滤掉旧任务
        ProjectConfig.objects.filter(project_id=self.test_project.id).update(
            custom_display_configs={"task_list_filter_days": True}
        )
        resp = self.client.get(path=self.task_url, data=query_params)
        self.assertTrue(resp.data["result"])
        task_ids = [task["id"] for task in resp.data["data"]["results"]]
        self.assertNotIn(old_taskflow_instance.id, task_ids)

        # 测试4: 配置为空字典时，应该过滤掉旧任务
        ProjectConfig.objects.filter(project_id=self.test_project.id).update(custom_display_configs={})
        resp = self.client.get(path=self.task_url, data=query_params)
        self.assertTrue(resp.data["result"])
        task_ids = [task["id"] for task in resp.data["data"]["results"]]
        self.assertNotIn(old_taskflow_instance.id, task_ids)

    def test_task_list_filter_days_disabled_with_status(self):
        """测试当配置了 task_list_filter_days 为 False 且带 task_instance_status 参数时，跳过日期过滤"""
        # 创建一个超过过滤天数的旧任务
        old_days = getattr(settings, "TASK_LIST_STATUS_FILTER_DAYS", 180) + 10
        old_create_time = datetime.datetime.now() - timedelta(days=old_days)
        old_start_time = datetime.datetime.now() - timedelta(days=old_days)

        old_root_id = "old_root_id_for_status"
        old_pipeline_instance = PipelineInstance.objects.create(
            instance_id=old_root_id,
            creator="creator",
            snapshot=self.test_snapshot,
            template=self.pipeline_template,
            is_finished=False,
            is_started=True,
            is_revoked=False,
        )
        # 更新创建时间和开始时间，使其超过过滤天数
        PipelineInstance.objects.filter(instance_id=old_root_id).update(
            create_time=old_create_time, start_time=old_start_time
        )
        old_pipeline_instance.refresh_from_db()

        old_taskflow_instance = TaskFlowInstance.objects.create(
            project=self.test_project,
            pipeline_instance=old_pipeline_instance,
            template_id=self.pipeline_template.id,
            engine_ver=2,
        )

        # 为旧任务创建失败状态
        State.objects.create(node_id="old_node_id", root_id=old_root_id, name=states.FAILED, version="version")

        # 配置 task_list_filter_days 为 False
        ProjectConfig.objects.create(
            project_id=self.test_project.id,
            custom_display_configs={"task_list_filter_days": False},
        )

        # 测试带 task_instance_status 参数时，应该包含旧任务
        query_params = {
            "project__id": self.test_project.id,
            "task_instance_status": "failed",
        }
        resp = self.client.get(path=self.task_url, data=query_params)
        self.assertTrue(resp.data["result"])
        # 旧任务应该被包含
        task_ids = [task["id"] for task in resp.data["data"]["results"]]
        self.assertIn(old_taskflow_instance.id, task_ids)

        # 测试没有配置时，应该过滤掉旧任务
        ProjectConfig.objects.filter(project_id=self.test_project.id).delete()
        resp = self.client.get(path=self.task_url, data=query_params)
        self.assertTrue(resp.data["result"])
        task_ids = [task["id"] for task in resp.data["data"]["results"]]
        self.assertNotIn(old_taskflow_instance.id, task_ids)

    def test_task_list_filter_days_without_project_id(self):
        """测试没有 project__id 参数时，应该正常进行日期过滤"""
        # 创建一个超过过滤天数的旧任务
        old_days = getattr(settings, "TASK_LIST_STATUS_FILTER_DAYS", 180) + 10
        old_create_time = datetime.datetime.now() - timedelta(days=old_days)

        old_root_id = "old_root_id_no_project"
        old_pipeline_instance = PipelineInstance.objects.create(
            instance_id=old_root_id,
            creator="creator",
            snapshot=self.test_snapshot,
            template=self.pipeline_template,
            is_finished=False,
            is_started=True,
            is_revoked=False,
        )
        # 更新创建时间，使其超过过滤天数
        PipelineInstance.objects.filter(instance_id=old_root_id).update(create_time=old_create_time)
        old_pipeline_instance.refresh_from_db()

        old_taskflow_instance = TaskFlowInstance.objects.create(
            project=self.test_project,
            pipeline_instance=old_pipeline_instance,
            template_id=self.pipeline_template.id,
            engine_ver=2,
        )

        # 即使项目配置了 task_list_filter_days 为 False，但没有 project__id 参数时，应该过滤掉旧任务
        ProjectConfig.objects.create(
            project_id=self.test_project.id,
            custom_display_configs={"task_list_filter_days": False},
        )

        query_params = {}  # 没有 project__id
        resp = self.client.get(path=self.task_url, data=query_params)
        self.assertTrue(resp.data["result"])
        task_ids = [task["id"] for task in resp.data["data"]["results"]]
        # 应该过滤掉旧任务
        self.assertNotIn(old_taskflow_instance.id, task_ids)


class _NodeExecutionRecordQuerySet(object):
    def __init__(self, rows):
        self.rows = rows
        self.count_called = False
        self.sliced_limits = []

    def order_by(self, *args):
        return self

    def values(self, *args):
        return self

    def count(self):
        self.count_called = True
        return 100

    def __len__(self):
        raise AssertionError("node_execution_record should not evaluate the full queryset")

    def __getitem__(self, item):
        self.sliced_limits.append((item.start, item.stop))
        return self.rows[item]


class TestTaskInstanceNodeExecutionRecord(SimpleTestCase):
    def test_node_execution_record_counts_without_evaluating_queryset(self):
        rows = [
            {"archived_time": datetime.datetime(2026, 1, 1, 10, 0, 0), "elapsed_time": 10},
            {"archived_time": datetime.datetime(2026, 1, 1, 10, 1, 0), "elapsed_time": 12},
        ]
        queryset = _NodeExecutionRecordQuerySet(rows)
        request = SimpleNamespace(query_params={"template_node_id": "node-id"})
        view = TaskFlowInstanceViewSet()

        with patch.object(TaskFlowInstanceViewSet, "get_object", return_value=SimpleNamespace(template_id=1)):
            with patch(
                "gcloud.core.apis.drf.viewsets.taskflow.TaskflowExecutedNodeStatistics.objects.filter",
                return_value=queryset,
            ):
                response = view.node_execution_record(request)

        self.assertTrue(queryset.count_called)
        self.assertEqual(queryset.sliced_limits, [(None, settings.MAX_RECORDED_NODE_EXECUTION_TIMES)])
        self.assertEqual(response.data["total"], 100)
        self.assertEqual(len(response.data["execution_time"]), 2)
