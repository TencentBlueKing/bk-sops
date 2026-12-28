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

from django.test import SimpleTestCase, override_settings

from gcloud.taskflow3.apis.drf.viewsets.engine_v2_node_log import EngineV2NodeLogView
from gcloud.taskflow3.domains.node_log import PaaS3NodeLogDataSource, validate_node_log_params


class EngineV2NodeLogTestCase(SimpleTestCase):
    def test_validate_node_log_params_accepts_valid_and_rejects_invalid(self):
        validate_node_log_params("n1234567890abcdef1234567890abcde", "v1.0.0")
        validate_node_log_params("550e8400-e29b-41d4-a716-446655440000", "abc_123:def")

        for bad_node, bad_ver in (
            ("node id with space", "v1"),
            ("node*", "v1"),
            ("node", "v1 OR 1:1"),
            ("", "v1"),
            ("n" * 65, "v1"),
        ):
            with self.assertRaises(ValueError):
                validate_node_log_params(bad_node, bad_ver)

    @override_settings(
        NODE_LOG_DATA_SOURCE_CONFIG={"url": "http://log.example.com/{module_name}/{code}"},
        APP_CODE="bk_sops",
        SECRET_KEY="secret",
        PAASV3_APIGW_API_TOKEN="",
    )
    @patch("gcloud.taskflow3.domains.node_log.requests.get")
    def test_paas3_data_source_rejects_invalid_params_before_request(self, mock_get):
        ds = PaaS3NodeLogDataSource()
        result = ds.fetch_node_logs("node OR *", "v1")
        self.assertFalse(result["result"])
        mock_get.assert_not_called()

    @patch("gcloud.taskflow3.apis.drf.viewsets.engine_v2_node_log.NodeLogDataSourceFactory")
    @patch("gcloud.taskflow3.apis.drf.viewsets.engine_v2_node_log.TaskFlowInstance.objects.filter")
    def test_view_validates_params_and_task_node_ownership(self, mock_filter, mock_factory):
        view = EngineV2NodeLogView()
        request = SimpleNamespace(user=SimpleNamespace(tenant_id="tenant-a"), query_params={})

        # Invalid node_id format -> 400
        resp_bad = view.get(request, project_id=1, task_id=10, node_id="bad node", version="v1")
        self.assertEqual(resp_bad.status_code, 400)
        mock_filter.assert_not_called()

        # Task outside project/tenant -> 404
        mock_filter.return_value.first.return_value = None
        resp_missing = view.get(request, project_id=1, task_id=10, node_id="n1234", version="v1")
        self.assertEqual(resp_missing.status_code, 404)
        self.assertEqual(mock_filter.call_args.kwargs["project__tenant_id"], "tenant-a")

        # Node does not belong to task -> 404
        mock_task = MagicMock()
        mock_task.has_node.return_value = False
        mock_filter.return_value.first.return_value = mock_task
        resp_not_owned = view.get(request, project_id=1, task_id=10, node_id="n1234", version="v1")
        self.assertEqual(resp_not_owned.status_code, 404)
        mock_factory.assert_not_called()

        # Valid task & node -> 200
        mock_task.has_node.return_value = True
        mock_factory.return_value.data_source.fetch_node_logs.return_value = {
            "result": True,
            "data": {"logs": "hello", "page_info": {}},
        }
        resp_ok = view.get(request, project_id=1, task_id=10, node_id="n1234", version="v1")
        self.assertEqual(resp_ok.status_code, 200)
        self.assertTrue(resp_ok.data["result"])
