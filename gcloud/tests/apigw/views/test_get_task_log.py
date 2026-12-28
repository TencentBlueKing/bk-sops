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

import ujson as json
from bkapi_client_core.exceptions import HTTPResponseError, ReadTimeout
from django.conf import settings
from mock import MagicMock, patch

from gcloud import err_code
from gcloud.exceptions import APIError
from gcloud.iam_auth.exceptions import IAMPermissionDenied
from gcloud.tests.mock import MockProject, MockTaskFlowInstance
from gcloud.tests.mock_settings import PROJECT_GET, TASKINSTANCE_GET
from pipeline_plugins.components.collections.sites.open.job.base import get_job_instance_log

from .utils import APITest

TEST_PROJECT_ID = "123"
TEST_PROJECT_NAME = "biz name"
TEST_BIZ_CC_ID = "123"
TEST_TASKFLOW_ID = "2"
TEST_NODE_ID = "node_id"
TEST_TRACE_ID = "trace_id"
TEST_PLUGIN_CODE = "plugin_code"


class GetTaskNodeLogAPITest(APITest):
    def url(self):
        return "/apigw/get_task_node_log/{task_id}/{project_id}/"

    @patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    def test_get_task_node_log__node_not_in_task(self):
        mock_taskflow = MockTaskFlowInstance(id=TEST_TASKFLOW_ID)
        mock_taskflow.has_node = MagicMock(return_value=False)

        with patch(TASKINSTANCE_GET, MagicMock(return_value=mock_taskflow)):
            with patch(
                "gcloud.apigw.views.get_task_node_log.fetch_task_node_log",
                MagicMock(return_value={"result": True, "message": "success", "data": "log"}),
            ) as mock_fetch_log:
                response = self.client.get(
                    path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID),
                    data={"node_id": TEST_NODE_ID, "version": "legacy"},
                )

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertEqual(data["code"], err_code.CONTENT_NOT_EXIST.code)
        mock_taskflow.has_node.assert_called_once_with(TEST_NODE_ID)
        mock_fetch_log.assert_not_called()


class GetTaskPluginLogAPITest(APITest):
    def url(self):
        return "/apigw/get_task_plugin_log/{task_id}/{project_id}/"

    @patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    def test_get_task_plugin_log__node_not_in_task(self):
        mock_taskflow = MockTaskFlowInstance(id=TEST_TASKFLOW_ID)
        mock_taskflow.has_node = MagicMock(return_value=False)

        with patch(TASKINSTANCE_GET, MagicMock(return_value=mock_taskflow)):
            with patch(
                "gcloud.apigw.views.get_task_plugin_log.fetch_task_plugin_log",
                MagicMock(return_value={"result": True, "message": "success", "data": {"logs": "log"}}),
            ) as mock_fetch_log:
                response = self.client.get(
                    path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID),
                    data={"node_id": TEST_NODE_ID, "trace_id": TEST_TRACE_ID, "plugin_code": TEST_PLUGIN_CODE},
                )

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertEqual(data["code"], err_code.CONTENT_NOT_EXIST.code)
        mock_taskflow.has_node.assert_called_once_with(TEST_NODE_ID)
        mock_fetch_log.assert_not_called()

    @patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    def test_get_task_plugin_log__trace_id_not_in_node(self):
        mock_taskflow = MockTaskFlowInstance(id=TEST_TASKFLOW_ID)
        mock_taskflow.has_node = MagicMock(return_value=True)
        execution_data = MagicMock(outputs={"trace_id": "other_trace_id"}, inputs={"plugin_code": TEST_PLUGIN_CODE})

        with patch(TASKINSTANCE_GET, MagicMock(return_value=mock_taskflow)):
            with patch(
                "gcloud.apigw.log_auth.get_execution_data_for_node",
                MagicMock(return_value=(execution_data, None)),
            ) as mock_get_execution_data:
                with patch(
                    "gcloud.apigw.views.get_task_plugin_log.fetch_task_plugin_log",
                    MagicMock(return_value={"result": True, "message": "success", "data": {"logs": "log"}}),
                ) as mock_fetch_log:
                    response = self.client.get(
                        path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID),
                        data={"node_id": TEST_NODE_ID, "trace_id": TEST_TRACE_ID, "plugin_code": TEST_PLUGIN_CODE},
                    )

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertEqual(data["code"], err_code.CONTENT_NOT_EXIST.code)
        mock_taskflow.has_node.assert_called_once_with(TEST_NODE_ID)
        mock_get_execution_data.assert_called_once_with("get_task_plugin_log", TEST_NODE_ID)
        mock_fetch_log.assert_not_called()


class GetNodeJobExecutedLogAPITest(APITest):
    def url(self):
        return "/apigw/get_node_job_executed_log/{task_id}/{project_id}/"

    @patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    def test_get_node_job_executed_log__node_not_in_task(self):
        mock_taskflow = MockTaskFlowInstance(id=TEST_TASKFLOW_ID)
        mock_taskflow.has_node = MagicMock(return_value=False)

        with patch(TASKINSTANCE_GET, MagicMock(return_value=mock_taskflow)):
            with patch(
                "gcloud.apigw.views.get_node_job_executed_log.fetch_node_job_executed_log",
                MagicMock(return_value={"result": True, "message": "success", "logs": "log"}),
            ) as mock_fetch_log:
                response = self.client.get(
                    path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_PROJECT_ID),
                    data={"node_id": TEST_NODE_ID},
                )

        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertEqual(data["code"], err_code.CONTENT_NOT_EXIST.code)
        mock_taskflow.has_node.assert_called_once_with(TEST_NODE_ID)
        mock_fetch_log.assert_not_called()

    @patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    @patch(TASKINSTANCE_GET)
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_execution_data_for_node")
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_job_instance_log")
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_client_by_username")
    def test_external_job_log_uses_caller_and_preserves_denial(self, client, get_log, execution, get_task, get_project):
        get_task.return_value.has_node.return_value = True
        execution.return_value = (MagicMock(inputs={}, outputs={"job_inst_id": 7}), None)
        get_log.return_value = {"result": False, "message": "denied"}
        response = self.client.get(
            path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_BIZ_CC_ID),
            data={"node_id": TEST_NODE_ID},
            HTTP_BK_USERNAME="tester",
        )
        client.assert_called_once_with("tester", stage=settings.BK_APIGW_STAGE_NAME)
        get_log.assert_called_once()
        self.assertEqual(get_log.call_args[0][1], client.return_value)
        data = json.loads(response.content)
        self.assertFalse(data["result"])
        self.assertEqual(data["message"], "denied")
        self.assertEqual(data["logs"], "")

    @patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    @patch(TASKINSTANCE_GET)
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_execution_data_for_node")
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_job_instance_log")
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_client_by_username")
    def test_external_legacy_component_uses_node_output(self, client, get_log, execution, get_task, get_project):
        node = MagicMock(inputs={"biz_cc_id": 789}, outputs={"job_inst_id": 7})
        execution.return_value = (node, None)
        get_log.return_value = {"result": True, "data": "log"}
        url = self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_BIZ_CC_ID)
        params = {"node_id": TEST_NODE_ID, "component_code": "job_execute_task_v2"}
        result = json.loads(self.client.get(url, params, HTTP_BK_USERNAME="tester").content)
        self.assertTrue(result["result"], result)
        self.assertEqual(result["logs"], "log")
        self.assertEqual(get_log.call_args[0][3:7], (7, 789, None, "biz"))
        client.assert_called_once_with("tester", stage=settings.BK_APIGW_STAGE_NAME)

        node.outputs = {}
        result = json.loads(self.client.get(url, params, HTTP_BK_USERNAME="tester").content)
        self.assertFalse(result["result"])
        get_log.assert_called_once()

    @patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    @patch(TASKINSTANCE_GET)
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_execution_data_for_node")
    @patch("pipeline_plugins.components.utils.cc.get_bk_username_by_tenant", return_value="admin")
    @patch("pipeline_plugins.components.utils.cc.get_client_by_username")
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_client_by_username")
    def test_biz_set_request_error_returns_empty_logs(
        self, job_client, cc_client, username, execution, get_task, get_project
    ):
        inputs = {"all_biz_job_config": {"all_biz_cc_id": "456"}, "biz_cc_id": 456}
        execution.return_value = (MagicMock(inputs=inputs, outputs={"job_inst_id": 7}), None)
        url = self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_BIZ_CC_ID)
        headers = {"HTTP_BK_USERNAME": "tester", "HTTP_X_BK_TENANT_ID": "tenant-a"}
        lookup = cc_client.return_value.api.list_business_set
        for reply in (
            ReadTimeout("CMDB timeout"),
            HTTPResponseError(response=MagicMock(status_code=503)),
            {},
            {"data": {"info": []}},
            {"result": False, "message": "CMDB error"},
            {"result": True},
            {"result": True, "data": None},
            {"result": True, "data": {}},
            {"result": "false", "data": {"info": []}},
            {"result": True, "data": {"info": {}}},
            {"result": True, "data": {"info": "invalid"}},
        ):
            with self.subTest(reply=reply):
                lookup.reset_mock()
                lookup.side_effect = [reply]
                response = self.client.get(url, {"node_id": TEST_NODE_ID}, **headers)
                lookup.assert_called_once()
                self.assertEqual(lookup.call_args[1]["headers"], {"X-Bk-Tenant-Id": "tenant-a"})
                self.assertEqual(lookup.call_args[0][0]["bk_biz_set_filter"]["rules"][0]["value"], 456)
                job_client.assert_not_called()
                self.assertEqual(response.status_code, 200)
                data = json.loads(response.content)
                self.assertTrue(data.pop("trace_id"))
                self.assertEqual(data, {"result": False, "message": "get biz set info failed", "logs": ""})

    @patch("gcloud.apigw.views.get_node_job_executed_log.BambooDjangoRuntime")
    @patch("gcloud.apigw.views.get_node_job_executed_log.has_biz_set")
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_job_instance_log")
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_client_by_username")
    def test_inner_job_log_preserves_requested_scope(self, client, get_log, has_biz_set, runtime):
        node = MagicMock(outputs={"job_inst_id": 7})
        runtime.return_value.get_execution_data.return_value = node
        get_log.return_value = {"result": True, "data": "log"}
        url = "/apigw/inner/get_node_job_executed_log/"
        headers = {"HTTP_BK_USERNAME": "tester", "HTTP_X_BK_TENANT_ID": "tenant-a"}
        for inputs, extra, scope in [
            ({"biz_cc_id": 456}, {"job_scope_type": "biz_set"}, "biz_set"),
            ({"all_biz_cc_id": 456}, {"component_code": "all_biz_execute_job_plan"}, "biz"),
        ]:
            with self.subTest(inputs=inputs):
                node.inputs = inputs
                params = {"node_id": TEST_NODE_ID, "bk_biz_id": 123, **extra}
                result = json.loads(self.client.get(url, params, **headers).content)
                self.assertTrue(result["result"], result)
                self.assertEqual(get_log.call_args[0][0], "tenant-a")
                self.assertEqual(get_log.call_args[0][3:7], (7, "123", None, scope))
        has_biz_set.assert_not_called()
        get_log.reset_mock()
        params = {"node_id": TEST_NODE_ID, "bk_biz_id": 123, "component_code": "unknown"}
        result = json.loads(self.client.get(url, params, **headers).content)
        self.assertFalse(result["result"])
        get_log.assert_not_called()

    @patch("gcloud.apigw.views.get_node_job_executed_log_for_inner.fetch_node_job_executed_log")
    def test_inner_job_log_preserves_system_account(self, fetch):
        fetch.return_value = {"result": True, "logs": "log"}
        response = self.client.get(
            "/apigw/inner/get_node_job_executed_log/",
            data={"node_id": TEST_NODE_ID, "bk_biz_id": TEST_BIZ_CC_ID},
            HTTP_BK_USERNAME="tester",
        )
        self.assertTrue(json.loads(response.content)["result"])
        self.assertEqual(fetch.call_args[1]["username"], settings.SYSTEM_USE_API_ACCOUNT)

    @patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_client_by_username")
    @patch(
        "gcloud.apigw.views.get_node_job_executed_log.ProjectViewInterceptor.process",
        side_effect=IAMPermissionDenied([]),
    )
    def test_project_denial_stops_job_lookup(self, project_view, client, get_project):
        response = self.client.get(
            path=self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_BIZ_CC_ID),
            data={"node_id": TEST_NODE_ID},
            HTTP_BK_USERNAME="tester",
        )
        project_view.assert_called_once()
        self.assertFalse(json.loads(response.content)["result"])
        self.assertEqual(json.loads(response.content)["code"], 499)
        client.assert_not_called()

    @patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    @patch(TASKINSTANCE_GET)
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_execution_data_for_node")
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_client_by_username")
    def test_file_job_logs_match_ip_across_instances(self, client, execution, get_task, get_project):
        node = MagicMock(inputs={"biz_cc_id": 789}, outputs={"job_instance_id_list": [901, 902]})
        execution.return_value = (node, None)
        api = client.return_value.api

        def status(params, headers):
            ip = {901: "127.0.0.1", 902: "127.0.0.2"}[params["job_instance_id"]]
            step = {"step_instance_id": 1, "step_ip_result_list": [{"ip": ip, "bk_cloud_id": 0}]}
            return {"result": True, "data": {"step_instance_list": [step]}}

        api.get_job_instance_status.side_effect = status
        api.get_job_instance_ip_log.return_value = {
            "result": True,
            "data": {"file_logs": [{"log_content": "a"}, {"log_content": "b"}]},
        }
        url = self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_BIZ_CC_ID)
        params = {"node_id": TEST_NODE_ID, "component_code": "job_fast_push_file", "target_ip": "127.0.0.2"}
        headers = {"HTTP_BK_USERNAME": "tester", "HTTP_X_BK_TENANT_ID": "tenant-a"}
        result = json.loads(self.client.get(url, params, **headers).content)
        self.assertTrue(result["result"], result)
        self.assertEqual(result["logs"], "a\nb")
        client.assert_called_once_with("tester", stage=settings.BK_APIGW_STAGE_NAME)
        calls = api.get_job_instance_status.call_args_list
        self.assertEqual([c[0][0]["job_instance_id"] for c in calls], [901, 902])
        api.get_job_instance_ip_log.assert_called_once()
        self.assertEqual(api.get_job_instance_ip_log.call_args[0][0]["job_instance_id"], 902)
        for call in calls + api.get_job_instance_ip_log.call_args_list:
            self.assertEqual(call[1]["headers"], {"X-Bk-Tenant-Id": "tenant-a"})
            self.assertEqual(call[0][0]["bk_scope_id"], "789")
            self.assertEqual(call[0][0]["bk_scope_type"], "biz")

        params["target_ip"] = "127.0.0.3"
        result = json.loads(self.client.get(url, params, **headers).content)
        self.assertFalse(result["result"])
        self.assertEqual(result["logs"], "")
        api.get_job_instance_ip_log.assert_called_once()

        # 省略 component_code 时仍按节点输入识别业务集。匹配到了 IP 但日志为空仍属于成功。
        node.inputs = {"all_biz_cc_id": 1234, "biz_cc_id": 789}
        del params["component_code"]
        params["target_ip"] = "127.0.0.1"
        api.get_job_instance_ip_log.return_value = {"result": True, "data": {"log_content": ""}}
        for extra in [{}, {"component_code": "all_biz_job_fast_push_file"}]:
            with self.subTest(extra=extra):
                with patch(
                    "gcloud.apigw.views.get_node_job_executed_log.has_biz_set", return_value=True
                ) as has_biz_set:
                    result = json.loads(self.client.get(url, {**params, **extra}, **headers).content)
                has_biz_set.assert_called_once_with("tenant-a", 1234)
                self.assertTrue(result["result"], result)
                self.assertEqual(result["logs"], "")
                self.assertEqual(api.get_job_instance_ip_log.call_args[0][0]["bk_scope_type"], "biz_set")
                self.assertEqual(api.get_job_instance_ip_log.call_args[0][0]["bk_scope_id"], "1234")

    @patch(PROJECT_GET, return_value=MockProject(project_id=456, bk_biz_id=TEST_BIZ_CC_ID))
    @patch(TASKINSTANCE_GET)
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_execution_data_for_node")
    @patch("gcloud.apigw.views.get_node_job_executed_log.get_client_by_username")
    def test_invalid_job_response_discards_previous_instance_logs(self, client, execution, get_task, get_project):
        execution.return_value = (MagicMock(inputs={}, outputs={"job_instance_id_list": [1, 2]}), None)
        api = client.return_value.api
        step = {"step_instance_id": 1, "step_ip_result_list": [{"ip": "127.0.0.1", "bk_cloud_id": 0}]}
        status = {"result": True, "data": {"step_instance_list": [step]}}
        log = {"result": True, "data": {"log_content": "first"}}
        url = self.url().format(task_id=TEST_TASKFLOW_ID, project_id=TEST_BIZ_CC_ID)
        failures = [
            ReadTimeout("timeout"),
            HTTPResponseError(response=MagicMock(status_code=503)),
            {},
            {"result": "false", "data": {}},
            {"result": True},
            {"result": True, "data": None},
            {"result": True, "data": {}},
        ]
        for stage, replies in [
            (
                "status",
                failures
                + [
                    {"result": True, "data": {"step_instance_list": None}},
                    {"result": True, "data": {"step_instance_list": [{"step_instance_id": 1}]}},
                    {
                        "result": True,
                        "data": {"step_instance_list": [{"step_instance_id": 1, "step_ip_result_list": [{}]}]},
                    },
                ],
            ),
            (
                "log",
                failures
                + [
                    {"result": True, "data": {"file_logs": [None]}},
                    {"result": True, "data": {"file_logs": [{}]}},
                    {"result": True, "data": {"log_type": 2}},
                    {"result": True, "data": {"log_type": 1, "log_content": 42}},
                    {"result": True, "data": {"log_type": True}},
                ],
            ),
        ]:
            for reply in replies:
                with self.subTest(stage=stage, reply=reply):
                    api.get_job_instance_status.side_effect = [status, reply if stage == "status" else status]
                    api.get_job_instance_ip_log.side_effect = [log, reply]
                    response = self.client.get(url, {"node_id": TEST_NODE_ID}, HTTP_BK_USERNAME="tester")
                    self.assertEqual(response.status_code, 200)
                    result = json.loads(response.content)
                    self.assertFalse(result["result"])
                    self.assertEqual(result["logs"], "")
                    self.assertTrue(result["message"])

        for empty in [{"log_content": ""}, {"file_logs": []}, {"log_type": 1}, {"log_type": 1, "log_content": None}]:
            with self.subTest(empty=empty):
                api.get_job_instance_status.side_effect = [status, status]
                api.get_job_instance_ip_log.side_effect = [log, {"result": True, "data": empty}]
                response = self.client.get(url, {"node_id": TEST_NODE_ID}, HTTP_BK_USERNAME="tester")
                data = json.loads(response.content)
                self.assertTrue(data.pop("trace_id"))
                self.assertEqual(data, {"result": True, "message": "success", "logs": "first"})

    @patch("pipeline_plugins.components.collections.sites.open.job.base.settings.ENABLE_IPV6", True)
    def test_job_log_preserves_host_id_and_plugin_behavior(self):
        client = MagicMock()
        host = {"bk_cloud_id": 0, "bk_host_id": 8}
        step = {"step_instance_id": 1, "step_ip_result_list": [host]}
        client.api.get_job_instance_status.return_value = {"result": True, "data": {"step_instance_list": [step]}}
        client.api.get_job_instance_ip_log.return_value = {"result": True, "data": {"log_content": "log"}}
        args = ("tenant-a", client, MagicMock(), 7, 456)
        self.assertEqual(get_job_instance_log(*args, for_node_log=True)["data"], "log")
        self.assertEqual(client.api.get_job_instance_ip_log.call_args[0][0]["bk_host_id"], 8)
        self.assertEqual(get_job_instance_log(*args), {"result": True, "data": "log"})
        client.api.get_job_instance_status.side_effect = ReadTimeout("timeout")
        with self.assertRaises(ReadTimeout):
            get_job_instance_log(*args)

    @patch("pipeline_plugins.components.collections.sites.open.job.base.settings.ENABLE_IPV6", True)
    def test_target_ip_ignores_other_hosts_without_ip(self):
        client = MagicMock()
        api = client.api
        target = {"ip": "127.0.0.1", "bk_host_id": 7, "bk_cloud_id": 0}
        other = {"bk_host_id": 8, "bk_cloud_id": 0}
        api.get_job_instance_ip_log.return_value = {"result": True, "data": {"log_content": "matched"}}
        for host in [other, dict(other, ip=None), dict(other, ip="")]:
            for hosts in [[target, host], [host, target], [host]]:
                with self.subTest(hosts=hosts):
                    step = {"step_instance_id": 1, "step_ip_result_list": hosts}
                    api.get_job_instance_status.return_value = {"result": True, "data": {"step_instance_list": [step]}}
                    api.get_job_instance_ip_log.reset_mock()
                    result = get_job_instance_log(
                        "tenant-a", client, MagicMock(), 7, 456, target_ip=target["ip"], for_node_log=True
                    )
                    self.assertEqual(result["matched_target_ip"], target in hosts)
                    if target in hosts:
                        self.assertEqual(result["data"], "matched")
                        api.get_job_instance_ip_log.assert_called_once()
                        self.assertEqual(api.get_job_instance_ip_log.call_args[0][0]["bk_host_id"], 7)
                    else:
                        api.get_job_instance_ip_log.assert_not_called()

        # 未提供任何主机标识，或目标主机缺少云区域时，不能返回部分日志。
        for hosts in [[target, {}], [{"ip": target["ip"], "bk_host_id": 7}]]:
            with self.subTest(hosts=hosts):
                step = {"step_instance_id": 1, "step_ip_result_list": hosts}
                api.get_job_instance_status.return_value = {"result": True, "data": {"step_instance_list": [step]}}
                api.get_job_instance_ip_log.reset_mock()
                with self.assertRaises(APIError):
                    get_job_instance_log(
                        "tenant-a", client, MagicMock(), 7, 456, target_ip=target["ip"], for_node_log=True
                    )
                api.get_job_instance_ip_log.assert_not_called()
