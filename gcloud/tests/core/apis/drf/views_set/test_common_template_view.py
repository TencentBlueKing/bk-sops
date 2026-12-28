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

from unittest.mock import PropertyMock, patch

import factory
from django.db.models import signals
from django_test_toolkit.mixins.account import SuperUserMixin
from django_test_toolkit.mixins.blueking import LoginExemptMixin, StandardResponseAssertionMixin
from django_test_toolkit.mixins.drf import DrfPermissionExemptMixin
from django_test_toolkit.testcases import ToolkitApiTestCase
from pipeline.models import PipelineTemplate, Snapshot

from gcloud.common_template.models import CommonTemplate
from gcloud.core.apis.drf.viewsets.common_template import CommonTemplateViewSet
from gcloud.iam_auth import IAMMeta
from gcloud.tests.utils.login import mock_session_tenant


class TestCommonTemplateView(
    ToolkitApiTestCase,
    SuperUserMixin,
    LoginExemptMixin,
    DrfPermissionExemptMixin,
    StandardResponseAssertionMixin,
):
    @factory.django.mute_signals(signals.pre_save, signals.post_save)
    def setUp(self):
        super(TestCommonTemplateView, self).setUp()
        # 多租户模式下用户租户默认为空串，CommonTemplateViewSet 按租户过滤后取不到测试数据，
        # 这里显式把测试用户与测试数据统一到 default 租户
        self.superuser.tenant_id = "default"
        self.superuser.save(update_fields=["tenant_id"])
        mock_session_tenant(self, self.superuser)
        self.iam_instances_patcher = patch(
            "gcloud.core.apis.drf.viewsets.utils.IAMMixin.iam_get_instances_auth_actions", return_value=None
        )
        self.iam_instance_patcher = patch(
            "gcloud.core.apis.drf.viewsets.utils.IAMMixin.iam_get_instance_auth_actions", return_value=None
        )
        self.iam_permission_patcher = patch(
            "gcloud.core.apis.drf.viewsets.common_template.CommonTemplatePermission.check_permission",
            return_value=True,
        )
        self.timezone_patcher = patch("gcloud.core.middlewares.get_user_timezone", return_value=None)
        self.iam_instances_patcher.start()
        self.iam_instance_patcher.start()
        self.iam_permission_patcher.start()
        self.timezone_patcher.start()
        self.addCleanup(self.iam_instances_patcher.stop)
        self.addCleanup(self.iam_instance_patcher.stop)
        self.addCleanup(self.iam_permission_patcher.stop)
        self.addCleanup(self.timezone_patcher.stop)
        # 使用最小合法 pipeline_tree（包含 activities/gateways），避免保存流程模板时
        # set_has_subprocess_bit / count_pipeline_tree_nodes 读取对应字段抛 KeyError
        self.test_snapshot = Snapshot.objects.create_snapshot({"activities": {}, "gateways": {}})
        self.pipeline_template = PipelineTemplate.objects.create(
            template_id="template_id", creator="creator", snapshot=self.test_snapshot
        )
        self.template_url = "/api/v3/common_template/"
        self.common_template = CommonTemplate.objects.create(
            category="category",
            pipeline_template=self.pipeline_template,
        )
        self.mock_referencer_data = [
            {
                "template_type": "project",
                "id": 2,
                "name": "test_task_template",
                "project_id": 100,
                "project_name": "test_project",
            },
        ]

    def test_filter_project_template(self):
        query_params = {"project_id": 1}
        response = self.client.get(self.template_url, data=query_params)
        self.assertTrue(response.data["result"])
        self.assertIsNotNone(response.data["data"])

    @patch("gcloud.core.apis.drf.viewsets.common_template.get_iam_client")
    def test_common_template_auth_actions_include_create_task(self, get_iam_client):
        helper = CommonTemplateViewSet.iam_resource_helper("tenant_id")

        self.assertIn(IAMMeta.COMMON_FLOW_CREATE_TASK_ACTION, helper.actions)
        get_iam_client.assert_called_once_with(tenant_id="tenant_id")

    def test_update_common_template(self):
        self.template_url = "/api/v3/common_template/{}/update_specific_fields/".format(self.common_template.id)
        query_params = {"project_scope": ["1"]}
        # 测试快照使用最小 pipeline_tree，而 update_specific_fields 的校验会访问 instance.pipeline_tree，
        # 真实流程的 pipeline_tree 必然包含 activities 字段，这里 patch 为最小合法结构以聚焦接口行为校验
        with patch.object(CommonTemplate, "pipeline_tree", new_callable=PropertyMock, return_value={"activities": {}}):
            response = self.client.post(self.template_url, data=query_params, format="json")
        self.assertTrue(response.data["result"])
        self.assertIsNotNone(response.data["data"])

    def test_update_common_template_fail(self):
        with patch.object(CommonTemplate, "referencer", return_value=self.mock_referencer_data) as mock_referencer:
            self.template_url = "/api/v3/common_template/{}/update_specific_fields/".format(self.common_template.id)
            query_params = {"project_scope": ["1"]}
            response = self.client.post(self.template_url, data=query_params, format="json")
            self.assertFalse(response.data["result"])
            mock_referencer.assert_called_once()
