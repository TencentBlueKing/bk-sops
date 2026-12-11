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

from gcloud.taskflow3.apis.drf.viewsets.engine_v2_node_log import EngineV2NodeLogView
from gcloud.taskflow3.domains.node_log import PaaS3NodeLogDataSource, validate_node_log_params

VIEW_MODULE = "gcloud.taskflow3.apis.drf.viewsets.engine_v2_node_log"
NODE_LOG_MODULE = "gcloud.taskflow3.domains.node_log"

NODE_ID = "0f9e3a1c-4d2b-4a56-9f0e-1a2b3c4d5e6f"
TENANT_ID = "default"


def _request():
    return SimpleNamespace(user=SimpleNamespace(username="tester", tenant_id=TENANT_ID), query_params={})


def _task_belongs_to_node(has_node=True):
    task = mock.MagicMock()
    task.has_node.return_value = has_node
    return task


class ValidateNodeLogParamsTestCase(TestCase):
    """SOPS-13：node_id/version 会拼进日志检索语句，必须限定格式避免 Lucene 语法注入。"""

    def test_accepts_uuid_node_id_and_plain_version(self):
        self.assertIsNone(validate_node_log_params(NODE_ID, "v1"))
        self.assertIsNone(validate_node_log_params(NODE_ID, "v1.0.0-alpha_1"))

    def test_rejects_non_uuid_node_id(self):
        self.assertIsNotNone(validate_node_log_params("node-1", "v1"))

    def test_rejects_lucene_operators(self):
        self.assertIsNotNone(validate_node_log_params(NODE_ID, 'v1 OR *'))
        self.assertIsNotNone(validate_node_log_params(NODE_ID, 'v1 AND __ext_json.node_id:*'))

    def test_rejects_empty_version(self):
        self.assertIsNotNone(validate_node_log_params(NODE_ID, ""))

    @mock.patch(f"{NODE_LOG_MODULE}.requests.get")
    def test_paas3_source_rejects_invalid_params_before_request(self, mocked_get):
        # 直接绕过 __init__，避免依赖 NODE_LOG_DATA_SOURCE_CONFIG 的部署配置
        data_source = object.__new__(PaaS3NodeLogDataSource)

        result = data_source.fetch_node_logs('x"} OR *', "v1")

        self.assertFalse(result["result"])
        mocked_get.assert_not_called()


class EngineV2NodeLogViewAuthTestCase(TestCase):
    """SOPS-13：权限校验对象(task_id)与数据对象(node_id)必须绑定到同一任务，
    否则持有任一任务 TASK_VIEW 的用户可以读走其他任务、其他项目的节点日志。"""

    def setUp(self):
        self.view = EngineV2NodeLogView()

    @mock.patch(f"{VIEW_MODULE}.NodeLogDataSourceFactory")
    @mock.patch(f"{VIEW_MODULE}.TaskFlowInstance")
    def test_rejects_injection_payload_in_node_id(self, mocked_model, mocked_factory):
        response = self.view.get(_request(), project_id=1, task_id=2, node_id='x"} OR *', version="v1")

        self.assertEqual(response.status_code, 400)
        mocked_model.objects.filter.assert_not_called()
        mocked_factory.assert_not_called()

    @mock.patch(f"{VIEW_MODULE}.NodeLogDataSourceFactory")
    @mock.patch(f"{VIEW_MODULE}.TaskFlowInstance")
    def test_rejects_malformed_version(self, mocked_model, mocked_factory):
        response = self.view.get(_request(), project_id=1, task_id=2, node_id=NODE_ID, version="v1 AND *")

        self.assertEqual(response.status_code, 400)
        mocked_model.objects.filter.assert_not_called()
        mocked_factory.assert_not_called()

    @mock.patch(f"{VIEW_MODULE}.NodeLogDataSourceFactory")
    @mock.patch(f"{VIEW_MODULE}.TaskFlowInstance")
    def test_task_lookup_is_scoped_by_project_and_tenant(self, mocked_model, mocked_factory):
        mocked_model.objects.filter.return_value.first.return_value = None

        response = self.view.get(_request(), project_id=1, task_id=2, node_id=NODE_ID, version="v1")

        self.assertEqual(response.status_code, 404)
        mocked_model.objects.filter.assert_called_once_with(
            id=2, project_id=1, project__tenant_id=TENANT_ID, is_deleted=False
        )
        mocked_factory.assert_not_called()

    @mock.patch(f"{VIEW_MODULE}.NodeLogDataSourceFactory")
    @mock.patch(f"{VIEW_MODULE}.TaskFlowInstance")
    def test_rejects_node_not_belonging_to_task(self, mocked_model, mocked_factory):
        task = _task_belongs_to_node(has_node=False)
        mocked_model.objects.filter.return_value.first.return_value = task

        response = self.view.get(_request(), project_id=1, task_id=2, node_id=NODE_ID, version="v1")

        self.assertEqual(response.status_code, 404)
        task.has_node.assert_called_once_with(NODE_ID)
        mocked_factory.assert_not_called()

    @mock.patch(f"{VIEW_MODULE}.NodeLogDataSourceFactory")
    @mock.patch(f"{VIEW_MODULE}.TaskFlowInstance")
    def test_returns_logs_when_node_belongs_to_task(self, mocked_model, mocked_factory):
        task = _task_belongs_to_node(has_node=True)
        mocked_model.objects.filter.return_value.first.return_value = task
        data_source = mocked_factory.return_value.data_source
        data_source.fetch_node_logs.return_value = {
            "result": True,
            "data": {"logs": "line", "page_info": {}},
            "message": "",
        }

        response = self.view.get(_request(), project_id=1, task_id=2, node_id=NODE_ID, version="v1")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["result"])
        data_source.fetch_node_logs.assert_called_once()
