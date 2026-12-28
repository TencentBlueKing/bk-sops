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
import json
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
from pipeline.core.data.base import DataObject

from pipeline_plugins.components.collections.sites.open.job import base
from pipeline_plugins.components.collections.sites.open.job.fast_push_file import v3_1, v4_0


def status(job_status, count=0, step_status=None):
    return {
        "result": True,
        "data": {
            "job_instance": {"status": job_status},
            "step_instance_list": [
                {"step_instance_id": 75, "status": step_status or job_status, "execute_count": count}
            ],
        },
    }


class FastPushFileRetryTest(SimpleTestCase):
    def setUp(self):
        self.client = MagicMock()
        self.job = self.client.jobv3
        self.job.operate_step_instance.return_value = {"result": True}
        self.service = v4_0.JobFastPushFileService()
        self.service.logger = MagicMock()
        self.service.root_pipeline_id = "root"
        self.service.id = "node"
        self.parent = DataObject({"executor": "tester", "biz_cc_id": 1})
        for module, name, value in [
            (v3_1, "get_client_by_user", self.client),
            (base, "get_client_by_user", self.client),
            (v3_1, "get_job_task_name", "test_task"),
            (v3_1, "get_job_instance_url", None),
            (self.service, "get_target_server_hybrid_with_host_id", (True, {"host_id_list": [1, 2]})),
            (self.service, "finish_schedule", None),
            (base, "batch_execute_func", None),
            (v3_1, "batch_execute_func", None),
            (v4_0, "batch_execute_func", None),
        ]:
            mock = patch.object(module, name, return_value=value)
            obj = mock.start()
            self.addCleanup(mock.stop)
            if name == "batch_execute_func":
                obj.side_effect = lambda fn, params, **kw: [{"params": p, "result": fn(**p)} for p in params]
        v3_1.get_job_instance_url.side_effect = lambda biz, job: "url/{}".format(job)

    def start(self, enabled="on", rolling=None, ids=(10,)):
        self.job.fast_transfer_file.side_effect = [
            {"result": True, "data": {"job_instance_id": i, "job_instance_name": "test"}} for i in ids
        ]
        self.data = DataObject(
            {
                "biz_cc_id": 1,
                "job_dispatch_attr": [
                    {"job_ip_list": "1,2", "job_account": "root", "job_target_path": "/tmp"} for i in ids
                ],
                "job_rolling_config": rolling or {},
                "retry_failed_ips": enabled,
            }
        )
        self.assertTrue(self.service.plugin_execute(self.data, self.parent))

    def poll(self, *results):
        self.data = DataObject(**json.loads(self.data.serializer()))
        self.job.get_job_instance_status.side_effect = results
        return self.service.plugin_schedule(self.data, self.parent)

    def test_default_uses_original_schedule(self):
        self.start(enabled=None)
        self.assertNotIn("rolling_config", self.job.fast_transfer_file.call_args[1])
        self.assertFalse(self.poll(status(4)))
        self.job.operate_step_instance.assert_not_called()

    def test_normal_success(self):
        self.start()
        self.assertTrue(self.poll(status(2)))
        self.assertTrue(self.poll(status(3)))
        self.assertEqual(self.data.outputs.success_count, 1)
        self.job.operate_step_instance.assert_not_called()

    def test_rolling_retry_keeps_original_job(self):
        self.start(rolling={"job_rolling_execute": ["open"], "job_rolling_expression": "10%", "job_rolling_mode": 1})
        self.assertEqual(self.job.fast_transfer_file.call_args[1]["rolling_config"], {"expression": "10%", "mode": 1})
        self.assertTrue(self.poll(status(15)))
        self.job.operate_step_instance.assert_not_called()
        self.assertTrue(self.poll(status(4)))
        self.assertTrue(self.poll(status(4)))
        self.job.operate_step_instance.assert_called_once_with(
            bk_scope_type="biz", bk_scope_id="1", bk_biz_id=1, job_instance_id=10, step_instance_id=75, operation_code=2
        )
        self.assertTrue(self.poll(status(3, 1)))
        self.assertEqual(self.data.outputs.job_instance_id_list, [10])
        self.job.fast_transfer_file.assert_called_once()

    def test_stop_and_incomplete_status_never_retry(self):
        for result in [
            status(8),
            status(10),
            status(11),
            status(4, step_status=8),
            status(4, None),
            {"result": True, "data": {"job_instance": {"status": 4}}},
        ]:
            self.start()
            self.assertFalse(self.poll(result))
        self.job.operate_step_instance.assert_not_called()

    def test_stale_failure_does_not_loop_forever(self):
        self.start()
        self.assertTrue(self.poll(status(4)))
        for _ in range(2):
            self.assertTrue(self.poll(status(4)))
        self.assertFalse(self.poll(status(4)))
        self.job.operate_step_instance.assert_called_once()

    def test_three_retries_only(self):
        self.start()
        for count in range(3):
            self.assertTrue(self.poll(status(4, count)))
        self.assertFalse(self.poll(status(4, 3)))
        self.assertEqual(self.job.operate_step_instance.call_count, 3)
        self.job.fast_transfer_file.assert_called_once()
        self.assertEqual(self.data.outputs.failure_inst_url, ["url/10"])

    def test_rejected_retry_and_other_job_still_running(self):
        self.start(ids=(210, 10))
        self.job.operate_step_instance.return_value = {"result": False, "message": "denied"}
        self.assertTrue(self.poll(status(2), status(4)))
        self.assertFalse(self.poll(status(3)))
        self.assertEqual(self.data.outputs.failure_inst_url, ["url/10"])
        self.assertEqual(self.data.outputs.success_count, 1)
        self.job.operate_step_instance.assert_called_once()
