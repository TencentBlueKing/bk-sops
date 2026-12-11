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
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from gcloud.iam_auth.exceptions import MultiAuthFailedException
from gcloud.iam_auth.utils import iam_multi_resource_auth_or_raise

UTILS_MODULE = "gcloud.iam_auth.utils"
GET_RESOURCE_FUNC = "resources_list_for_flows"


class IamMultiResourceAuthOrRaiseTestCase(SimpleTestCase):
    """SOPS-01：批量鉴权必须 Fail-Closed，请求的资源未全部解析时一律拒绝。

    资源解析（resources_list_for_flows 等）本身带 tenant_id 过滤，异租户 ID 会被过滤掉，
    因此“未全部解析”等价于“存在异租户或不存在的资源”。
    """

    def _call(self, resource_ids, resolved_ids, allowed=None):
        iam = MagicMock()
        iam.batch_is_allowed.return_value = allowed if allowed is not None else {}
        res_factory = MagicMock()
        res_factory.resources_list_for_flows.return_value = [
            [SimpleNamespace(id=str(resource_id))] for resource_id in resolved_ids
        ]

        with patch(f"{UTILS_MODULE}.get_iam_client", return_value=iam), patch(
            f"{UTILS_MODULE}.res_factory", res_factory
        ):
            iam_multi_resource_auth_or_raise("tester", "flow_view", resource_ids, GET_RESOURCE_FUNC, "tenant-a")

        return iam

    def test_empty_resource_ids_are_rejected(self):
        """空列表不能因为“没有可鉴权的资源”而放行。"""
        with self.assertRaises(MultiAuthFailedException):
            self._call([], [])

    def test_cross_tenant_resource_ids_are_rejected(self):
        """全部资源都被租户过滤掉时拒绝，且不再向 IAM 发起鉴权。"""
        iam = MagicMock()
        res_factory = MagicMock()
        res_factory.resources_list_for_flows.return_value = []

        with patch(f"{UTILS_MODULE}.get_iam_client", return_value=iam), patch(
            f"{UTILS_MODULE}.res_factory", res_factory
        ), self.assertRaises(MultiAuthFailedException):
            iam_multi_resource_auth_or_raise("tester", "flow_view", ["1", "2"], GET_RESOURCE_FUNC, "tenant-a")

        iam.batch_is_allowed.assert_not_called()

    def test_mixed_resource_ids_are_rejected(self):
        """部分资源解析不到时同样拒绝，避免用合法 ID 掩护异租户 ID。"""
        with self.assertRaises(MultiAuthFailedException):
            self._call(["1", "2"], ["1"], allowed={"1": True})

    def test_all_resolved_and_allowed_passes(self):
        """正常路径不回归：资源全部解析且 IAM 全部允许时通过。"""
        iam = self._call(["1", "2"], ["1", "2"], allowed={"1": True, "2": True})

        iam.batch_is_allowed.assert_called_once()

    def test_all_resolved_but_partly_denied_is_rejected(self):
        """既有行为不回归：IAM 拒绝任一资源时仍然抛出鉴权失败。"""
        with self.assertRaises(MultiAuthFailedException):
            self._call(["1", "2"], ["1", "2"], allowed={"1": True, "2": False})
