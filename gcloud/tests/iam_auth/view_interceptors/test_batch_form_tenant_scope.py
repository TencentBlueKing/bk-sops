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

from types import SimpleNamespace
from unittest import TestCase, mock

from gcloud.iam_auth import IAMMeta
from gcloud.iam_auth.exceptions import MultiAuthFailedException
from gcloud.iam_auth.view_interceptors import common_template, template

COMMON_RESOURCES = "gcloud.iam_auth.view_interceptors.common_template.res_factory.resources_list_for_common_flows"
COMMON_IAM_CLIENT = "gcloud.iam_auth.view_interceptors.common_template.get_iam_client"
PROJECT_RESOURCES = "gcloud.iam_auth.view_interceptors.template.res_factory.resources_list_for_flows"
PROJECT_CREATOR_IDS = "gcloud.iam_auth.view_interceptors.template.get_flow_creator_ids"
PROJECT_IAM_CLIENT = "gcloud.iam_auth.view_interceptors.template.get_iam_client"

TENANT_ID = "default"


def _resources(*template_ids):
    """按 res_factory 的返回结构构造资源列表：每个流程一组资源。"""
    return [[SimpleNamespace(id=str(template_id))] for template_id in template_ids]


def _request(*template_ids):
    return SimpleNamespace(
        user=SimpleNamespace(username="tester", tenant_id=TENANT_ID),
        data={"templates": [{"id": template_id, "version": ""} for template_id in template_ids]},
    )


class CommonTemplateBatchFormInterceptorTest(TestCase):
    """SOPS-12：公共流程批量取表单必须按 COMMON_FLOW_VIEW 鉴权，且资源解析不全时拒绝。"""

    def setUp(self):
        self.interceptor = common_template.BatchFormInterceptor()

    @mock.patch(COMMON_RESOURCES, return_value=_resources(1, 2))
    @mock.patch(COMMON_IAM_CLIENT)
    def test_allows_when_all_flows_permitted(self, mocked_get_iam_client, mocked_resources):
        mocked_get_iam_client.return_value.batch_is_allowed.return_value = {"1": True, "2": True}

        self.interceptor.process(_request(1, 2))

        mocked_resources.assert_called_once_with([1, 2], TENANT_ID)
        iam_request = mocked_get_iam_client.return_value.batch_is_allowed.call_args[0][0]
        self.assertEqual(iam_request.action.id, IAMMeta.COMMON_FLOW_VIEW_ACTION)

    @mock.patch(COMMON_RESOURCES, return_value=_resources(1, 2))
    @mock.patch(COMMON_IAM_CLIENT)
    def test_rejects_when_one_flow_denied(self, mocked_get_iam_client, mocked_resources):
        mocked_get_iam_client.return_value.batch_is_allowed.return_value = {"1": True, "2": False}

        with self.assertRaises(MultiAuthFailedException) as ctx:
            self.interceptor.process(_request(1, 2))

        self.assertEqual([resources[0].id for resources in ctx.exception.resources], ["2"])

    @mock.patch(COMMON_RESOURCES, return_value=_resources(1))
    @mock.patch(COMMON_IAM_CLIENT)
    def test_rejects_when_any_flow_unresolvable(self, mocked_get_iam_client, mocked_resources):
        """2 号流程属于其他租户或已被删除时必须整体拒绝，不能只校验解析到的 1 号。"""
        with self.assertRaises(MultiAuthFailedException):
            self.interceptor.process(_request(1, 2))

        mocked_get_iam_client.return_value.batch_is_allowed.assert_not_called()

    @mock.patch(COMMON_RESOURCES, return_value=[])
    @mock.patch(COMMON_IAM_CLIENT)
    def test_rejects_when_no_flow_resolvable(self, mocked_get_iam_client, mocked_resources):
        """旧实现命中空的 resources_list 会直接放行，这里必须拒绝。"""
        with self.assertRaises(MultiAuthFailedException):
            self.interceptor.process(_request(7))

        mocked_get_iam_client.return_value.batch_is_allowed.assert_not_called()

    @mock.patch(COMMON_RESOURCES, return_value=_resources(1))
    @mock.patch(COMMON_IAM_CLIENT)
    def test_rejects_when_batch_result_is_empty(self, mocked_get_iam_client, mocked_resources):
        mocked_get_iam_client.return_value.batch_is_allowed.return_value = {}

        with self.assertRaises(MultiAuthFailedException):
            self.interceptor.process(_request(1))


class ProjectBatchFormInterceptorTest(TestCase):
    """SOPS-12 同源分支：项目流程批量取表单不得因"解析不到资源"而放行。"""

    def setUp(self):
        self.interceptor = template.BatchFormInterceptor()

    @mock.patch(PROJECT_CREATOR_IDS, return_value=set())
    @mock.patch(PROJECT_RESOURCES, return_value=[])
    @mock.patch(PROJECT_IAM_CLIENT)
    def test_rejects_when_flow_unresolvable(self, mocked_get_iam_client, mocked_resources, mocked_creator_ids):
        with self.assertRaises(MultiAuthFailedException):
            self.interceptor.process(_request(5))

        mocked_get_iam_client.return_value.batch_is_allowed.assert_not_called()

    @mock.patch(PROJECT_CREATOR_IDS, return_value={"5"})
    @mock.patch(PROJECT_RESOURCES, return_value=[])
    @mock.patch(PROJECT_IAM_CLIENT)
    def test_allows_when_all_flows_created_by_user(self, mocked_get_iam_client, mocked_resources, mocked_creator_ids):
        """全部由本人创建的流程已由 IAM 本地授予权限，不需要再发起批量校验。"""
        self.interceptor.process(_request(5))

        mocked_get_iam_client.return_value.batch_is_allowed.assert_not_called()

    @mock.patch(PROJECT_CREATOR_IDS, return_value=set())
    @mock.patch(PROJECT_RESOURCES, return_value=_resources(5))
    @mock.patch(PROJECT_IAM_CLIENT)
    def test_rejects_when_one_flow_denied(self, mocked_get_iam_client, mocked_resources, mocked_creator_ids):
        mocked_get_iam_client.return_value.batch_is_allowed.return_value = {"5": False}

        with self.assertRaises(MultiAuthFailedException) as ctx:
            self.interceptor.process(_request(5))

        self.assertEqual([resources[0].id for resources in ctx.exception.resources], ["5"])
