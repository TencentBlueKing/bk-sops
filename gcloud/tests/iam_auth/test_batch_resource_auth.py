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
from gcloud.iam_auth.view_interceptors import common_template as common_interceptors
from gcloud.iam_auth.view_interceptors import template as template_interceptors


def _resource(rid):
    return [SimpleNamespace(id=str(rid))]


def _request(data, username="alice", tenant_id="tenant-a"):
    return SimpleNamespace(
        user=SimpleNamespace(username=username, tenant_id=tenant_id),
        data=data,
    )


class BatchResourceAuthTestCase(SimpleTestCase):
    @patch("gcloud.iam_auth.utils.get_iam_client")
    def test_iam_multi_resource_auth_rejects_empty_resource_ids(self, mock_get_iam):
        with self.assertRaises(MultiAuthFailedException):
            iam_multi_resource_auth_or_raise("alice", "flow_view", [], "resources_list_for_flows", "tenant-a")
        mock_get_iam.assert_called_once_with("tenant-a")

    @patch("gcloud.iam_auth.utils.res_factory.resources_list_for_flows")
    @patch("gcloud.iam_auth.utils.get_iam_client")
    def test_iam_multi_resource_auth_rejects_unresolved_ids(self, mock_get_iam, mock_resources):
        mock_resources.return_value = [_resource(1)]

        with self.assertRaises(MultiAuthFailedException):
            iam_multi_resource_auth_or_raise("alice", "flow_view", [1, 2], "resources_list_for_flows", "tenant-a")
        mock_get_iam.return_value.batch_is_allowed.assert_not_called()

    @patch("gcloud.iam_auth.utils.res_factory.resources_list_for_flows")
    @patch("gcloud.iam_auth.utils.get_iam_client")
    def test_iam_multi_resource_auth_allows_when_all_resolved_and_permitted(self, mock_get_iam, mock_resources):
        mock_resources.return_value = [_resource(1), _resource(2)]
        mock_get_iam.return_value.batch_is_allowed.return_value = {"1": True, "2": True}

        iam_multi_resource_auth_or_raise("alice", "flow_view", [1, 2], "resources_list_for_flows", "tenant-a")
        mock_get_iam.return_value.batch_is_allowed.assert_called_once()

    @patch("gcloud.iam_auth.view_interceptors.template.res_factory.resources_list_for_flows")
    @patch("gcloud.iam_auth.view_interceptors.template.get_flow_creator_ids", return_value=set())
    def test_template_batch_form_interceptor_rejects_unresolved_id(self, _creator_ids, mock_resources):
        mock_resources.return_value = [_resource(1)]
        req = _request({"templates": [{"id": 1}, {"id": 2}]})

        with self.assertRaises(MultiAuthFailedException):
            template_interceptors.BatchFormInterceptor().process(req)

    @patch("gcloud.iam_auth.view_interceptors.template.get_iam_client")
    @patch("gcloud.iam_auth.view_interceptors.template.get_flow_creator_ids", return_value={"1"})
    def test_template_batch_form_interceptor_allows_all_creator_owned(self, _creator_ids, mock_get_iam):
        req = _request({"templates": [{"id": 1}]})

        template_interceptors.BatchFormInterceptor().process(req)
        mock_get_iam.assert_not_called()

    @patch("gcloud.iam_auth.view_interceptors.template.res_factory.resources_list_for_flows")
    @patch("gcloud.iam_auth.view_interceptors.template.get_flow_creator_ids", return_value={"1"})
    def test_template_export_interceptor_rejects_unresolved_non_creator_id(self, _creator_ids, mock_resources):
        mock_resources.return_value = []
        req = _request({"template_id_list": [1, 2], "is_full": False})

        with self.assertRaises(MultiAuthFailedException):
            template_interceptors.ExportInterceptor().process(req)

    @patch("gcloud.iam_auth.view_interceptors.common_template.res_factory.resources_list_for_common_flows")
    @patch("gcloud.iam_auth.view_interceptors.common_template.get_iam_client")
    def test_common_export_interceptor_rejects_unresolved_ids(self, mock_get_iam, mock_resources):
        mock_resources.return_value = [_resource(10)]
        req = _request({"template_id_list": [10, 11], "is_full": False})

        with self.assertRaises(MultiAuthFailedException):
            common_interceptors.ExportInterceptor().process(req)
        mock_get_iam.return_value.batch_is_allowed.assert_not_called()

    @patch("gcloud.iam_auth.view_interceptors.common_template.res_factory.resources_list_for_common_flows")
    @patch("gcloud.iam_auth.view_interceptors.common_template.get_iam_client")
    def test_common_batch_form_interceptor_enforces_complete_resolution_and_iam(self, mock_get_iam, mock_resources):
        with self.assertRaises(MultiAuthFailedException):
            common_interceptors.BatchFormInterceptor().process(_request({"templates": []}))

        mock_resources.return_value = [_resource(10)]
        with self.assertRaises(MultiAuthFailedException):
            common_interceptors.BatchFormInterceptor().process(_request({"templates": [{"id": 10}, {"id": 11}]}))

        mock_resources.return_value = [_resource(10), _resource(11)]
        mock_iam = MagicMock()
        mock_iam.batch_is_allowed.return_value = {"10": True, "11": True}
        mock_get_iam.return_value = mock_iam

        common_interceptors.BatchFormInterceptor().process(_request({"templates": [{"id": 10}, {"id": 11}]}))
        mock_iam.batch_is_allowed.assert_called_once()
