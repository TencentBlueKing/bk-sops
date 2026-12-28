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

from django.utils.translation import ugettext_lazy as _
from pipeline.component_framework.component import Component
from pipeline.core.flow.io import StringItemSchema

from gcloud.conf import settings
from pipeline_plugins.components.collections.sites.open.job.fast_push_file import v3_1
from pipeline_plugins.components.utils.common import batch_execute_func

__group_name__ = _("作业平台(JOB)")

MAX_RETRIES = 3
MAX_STALE_POLLS = 3
RETRY_FAILED_IPS = 2
SUCCESS = 3
FAILED = 4


class JobFastPushFileService(v3_1.JobFastPushFileService):
    def inputs_format(self):
        return super().inputs_format() + [
            self.InputItem(
                name=_("失败 IP 自动重试"),
                key="retry_failed_ips",
                type="string",
                schema=StringItemSchema(description=_("off 关闭（默认），on 仅重试失败 IP，最多 3 次")),
            )
        ]

    def plugin_execute(self, data, parent_data):
        if data.get_one_of_inputs("retry_failed_ips") == "on":
            data.outputs.retry_state = {}
            data.outputs.failure_inst_url = []
        return super().plugin_execute(data, parent_data)

    def plugin_schedule(self, data, parent_data, callback_data=None):
        if data.get_one_of_inputs("retry_failed_ips") != "on":
            return super().plugin_schedule(data, parent_data, callback_data)

        client = v3_1.get_client_by_user(parent_data.inputs.executor)
        outputs = data.outputs
        params = [
            {
                "bk_scope_type": self.biz_scope_type,
                "bk_scope_id": str(data.inputs.biz_cc_id),
                "bk_biz_id": data.inputs.biz_cc_id,
                "job_instance_id": job_id,
            }
            for job_id in outputs.job_id_of_batch_execute
        ]
        results = batch_execute_func(client.jobv3.get_job_instance_status, params, interval_enabled=True)
        urls = dict(zip(outputs.job_instance_id_list, outputs.job_inst_url))
        pending = []
        for item in results:
            job_id = item["params"]["job_instance_id"]
            result = item["result"]
            if result["result"]:
                detail = result["data"]
                status = detail["job_instance"]["status"]
                if status == SUCCESS:
                    outputs.success_count += 1
                    continue
                # 未执行、执行中、等待用户和滚动等待均不能触发重试。
                if status in (1, 2, 7, 15) or (
                    status == FAILED and self._retry_failed_ips(client, item["params"], detail, outputs.retry_state)
                ):
                    pending.append(job_id)
                    continue
            else:
                self.logger.error("JOB %s 查询失败: %s", job_id, result.get("message"))
            outputs.failure_inst_url.append(urls[job_id])

        outputs.job_id_of_batch_execute = pending
        if pending:
            return True
        self.finish_schedule()
        if outputs.failure_inst_url or outputs.requests_error:
            outputs.ex_data = outputs.requests_error + "".join(
                "任务执行失败，<a href='{}' target='_blank'>前往作业平台(JOB)查看详情</a>\n".format(url)
                for url in outputs.failure_inst_url
            )
        return outputs.final_res and outputs.success_count == outputs.request_success_count

    def _retry_failed_ips(self, client, params, detail, retry_state):
        # 快速分发仅有一个步骤，不能把人工终止或缺少步骤信息当成执行失败。
        steps = detail.get("step_instance_list") or []
        if len(steps) != 1 or steps[0].get("status") != FAILED:
            return False
        step = steps[0]
        count = step.get("execute_count")
        job_id = str(params["job_instance_id"])
        if not step.get("step_instance_id") or type(count) is not int or not 0 <= count < MAX_RETRIES:
            return False
        # JOB 异步刷新状态，同一轮失败只提交一次。持久化后字典键为字符串。
        previous = retry_state.get(job_id)
        if previous and count < previous["expected_count"]:
            previous["stale_polls"] += 1
            if previous["stale_polls"] >= MAX_STALE_POLLS:
                self.logger.error("JOB %s 重试后执行次数未更新，停止自动重试", job_id)
                return False
            return True
        result = client.jobv3.operate_step_instance(
            **params, step_instance_id=step["step_instance_id"], operation_code=RETRY_FAILED_IPS
        )
        if not result["result"]:
            self.logger.error("JOB %s 失败 IP 重试请求失败: %s", job_id, result.get("message"))
            return False
        retry_state[job_id] = {"expected_count": count + 1, "stale_polls": 0}
        return True


class JobFastPushFileComponent(Component):
    name = _("快速分发文件")
    code = "job_fast_push_file"
    bound_service = JobFastPushFileService
    form = "%scomponents/atoms/job/fast_push_file/v4_0.js" % settings.STATIC_URL
    version = "v4.0"
    desc = v3_1.JobFastPushFileComponent.desc + _("8. V4.0 支持通过 JOB 对失败 IP 自动重试，默认关闭，最多重试 3 次。")
