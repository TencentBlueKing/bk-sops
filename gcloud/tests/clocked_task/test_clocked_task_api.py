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

import datetime
import json
from unittest.mock import MagicMock, patch

import pytz
from django.conf import settings
from django.urls import reverse
from django_test_toolkit.data_generation.faker_generator import DjangoModelFakerFactory
from django_test_toolkit.mixins.account import SuperUserMixin
from django_test_toolkit.mixins.blueking import LoginExemptMixin, StandardResponseAssertionMixin
from django_test_toolkit.mixins.drf import DrfPermissionExemptMixin
from django_test_toolkit.testcases import ToolkitApiTestCase

from gcloud.clocked_task.models import ClockedTask, DjangoCeleryBeatPeriodicTask
from gcloud.clocked_task.serializer import ClockedTaskSerializer
from gcloud.core.models import Project


class ClockedTaskFactory(DjangoModelFakerFactory):
    notify_receivers = "{}"
    notify_type = "[]"
    task_params = "{}"
    timezone = settings.TIME_ZONE

    class Meta:
        model = ClockedTask


class ClockedTaskTestCase(
    ToolkitApiTestCase,
    SuperUserMixin,
    LoginExemptMixin,
    DrfPermissionExemptMixin,
    StandardResponseAssertionMixin,
):
    # DrfPermissionExemptMixin需要指定，用于豁免对应权限认证
    VIEWSET_PATH = "gcloud.clocked_task.viewset.ClockedTaskViewSet"
    INITIAL_CLOCKED_TASK_NUMBER = 10

    def setUp(self):
        super().setUp()
        self.iam_instances_patcher = patch(
            "gcloud.clocked_task.viewset.ClockedTaskViewSet.iam_get_instances_auth_actions",
            return_value={},
        )
        self.iam_instance_patcher = patch(
            "gcloud.clocked_task.viewset.ClockedTaskViewSet.iam_get_instance_auth_actions",
            return_value=[],
        )
        self.flow_actions_patcher = patch(
            "gcloud.clocked_task.viewset.get_flow_allowed_actions_for_user",
            return_value={},
        )
        creator_template = MagicMock()
        creator_template.pipeline_template.creator = self.MOCK_SUPERUSER_NAME
        self.template_patcher = patch("gcloud.clocked_task.permissions.TaskTemplate.objects.filter")
        self.iam_permission_patcher = patch(
            "gcloud.clocked_task.permissions.ClockedTaskPermissions.iam_auth_check", return_value=None
        )
        self.timezone_patcher = patch("gcloud.core.middlewares.get_user_timezone", return_value=None)
        self.iam_instances_patcher.start()
        self.iam_instance_patcher.start()
        self.flow_actions_patcher.start()
        self.template_patcher.start().return_value.first.return_value = creator_template
        self.iam_permission_patcher.start()
        self.timezone_patcher.start()

    def tearDown(self):
        self.timezone_patcher.stop()
        self.iam_permission_patcher.stop()
        self.template_patcher.stop()
        self.flow_actions_patcher.stop()
        self.iam_instance_patcher.stop()
        self.iam_instances_patcher.stop()
        super().tearDown()

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # 创建一个测试项目
        cls.test_project = Project.objects.create(
            name="test_project",
            bk_biz_id=1,
            from_cmdb=True,
        )
        # 创建定时任务时关联到这个项目
        cls.clocked_tasks = []
        for _ in range(cls.INITIAL_CLOCKED_TASK_NUMBER):
            clocked_task = ClockedTaskFactory.create(project_id=cls.test_project.id)
            cls.clocked_tasks.append(clocked_task)

    @classmethod
    def tearDownClass(cls):
        ClockedTask.objects.all().delete()
        if hasattr(cls, "test_project"):
            cls.test_project.delete()
        super().tearDownClass()

    @patch("django.conf.settings.ENABLE_MULTI_TENANT_MODE", False)
    def test_list_action_fetch_all_objects(self):
        url = reverse("clocked_task-list")
        response = self.client.get(url)
        self.assertStandardSuccessResponse(response)
        self.assertEqual(len(response.data["data"]), len(self.clocked_tasks))

    @patch("django.conf.settings.ENABLE_MULTI_TENANT_MODE", False)
    def test_retrieve_action_fetch_specific_object(self):
        test_clocked_task = self.clocked_tasks[0]
        url = reverse("clocked_task-detail", args=[test_clocked_task.id])
        response = self.client.get(url)
        self.assertStandardSuccessResponse(response)
        self.assertEqual(test_clocked_task.task_name, response.data["data"]["task_name"])

    @patch("django.conf.settings.ENABLE_MULTI_TENANT_MODE", False)
    @patch("django.conf.settings.TASK_EXECUTION_TRACE_ENABLED", True)
    def test_create_clocked_task(self):

        task_serialized_data = ClockedTaskSerializer(instance=self.clocked_tasks[0]).data
        task_serialized_data.pop("id")
        plan_start_time = datetime.datetime.now(tz=pytz.timezone(settings.TIME_ZONE)) + datetime.timedelta(hours=1)
        task_serialized_data["plan_start_time"] = plan_start_time.strftime("%Y-%m-%d %H:%M:%S%z")
        task_serialized_data["task_parameters"] = {
            "constants": {},
            "template_schemes_id": [],
        }
        data = json.dumps(task_serialized_data)
        url = reverse("clocked_task-list")
        response = self.client.post(url, data=data, content_type="application/json")
        self.assertStandardSuccessResponse(response)
        self.assertEqual(ClockedTask.objects.count(), self.INITIAL_CLOCKED_TASK_NUMBER + 1)
        saved = ClockedTask.objects.get(pk=response.data["data"]["id"])
        scheduled = DjangoCeleryBeatPeriodicTask.objects.get(pk=saved.clocked_task_id)
        self.assertEqual(json.loads(scheduled.kwargs)["_apm_context"], {"source": "web"})
        self.assertNotIn("_apm_context", json.loads(saved.task_params))
        self.assertNotIn("_apm_context", response.data["data"]["task_parameters"])
        saved.modify_clock(plan_start_time + datetime.timedelta(hours=1))
        scheduled.refresh_from_db()
        self.assertEqual(json.loads(scheduled.kwargs)["_apm_context"], {"source": "web"})

    @patch("django.conf.settings.ENABLE_MULTI_TENANT_MODE", False)
    def test_create_clocked_task_with_multiple_appoint_method(self):
        task_serialized_data = ClockedTaskSerializer(instance=self.clocked_tasks[0]).data
        task_serialized_data.pop("id")
        plan_start_time = datetime.datetime.now(tz=pytz.timezone(settings.TIME_ZONE)) + datetime.timedelta(hours=1)
        task_serialized_data["plan_start_time"] = plan_start_time.strftime("%Y-%m-%d %H:%M:%S%z")
        task_serialized_data["task_parameters"] = {
            "constants": {},
            "exclude_task_nodes_id": [],
            "template_schemes_id": [1],
            "appoint_task_nodes_id": ["node1"],
        }
        data = json.dumps(task_serialized_data)
        url = reverse("clocked_task-list")
        response = self.client.post(url, data=data, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        res_data = json.loads(response.content)
        self.assertEqual(res_data["result"], False)

    @patch("django.conf.settings.ENABLE_MULTI_TENANT_MODE", False)
    def test_create_clocked_task_start_time_earlier_than_now(self):
        task_serialized_data = ClockedTaskSerializer(instance=self.clocked_tasks[0]).data
        task_serialized_data.pop("id")
        plan_start_time = datetime.datetime.now(tz=pytz.timezone(settings.TIME_ZONE)) - datetime.timedelta(hours=1)
        task_serialized_data["plan_start_time"] = plan_start_time.strftime("%Y-%m-%d %H:%M:%S%z")
        data = json.dumps(task_serialized_data)
        url = reverse("clocked_task-list")
        response = self.client.post(url, data=data, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        res_data = json.loads(response.content)
        self.assertEqual(res_data["result"], False)

    @patch("django.conf.settings.ENABLE_MULTI_TENANT_MODE", False)
    def test_update_clocked_task(self):
        task_id = self.clocked_tasks[0].id
        data = json.dumps({"template_name": "test_template"})
        url = reverse("clocked_task-detail", args=[task_id])
        response = self.client.patch(url, data=data, content_type="application/json")
        self.assertStandardSuccessResponse(response)
        modified_task = ClockedTask.objects.get(id=task_id)
        self.assertEqual(modified_task.template_name, "test_template")
