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
import base64
from functools import partial

from django.utils.translation import gettext_lazy as _
from pipeline.core.flow.activity import StaticIntervalGenerator
from pipeline.core.flow.io import BooleanItemSchema, IntItemSchema, StringItemSchema

from gcloud.conf import settings
from gcloud.constants import JobBizScopeType
from gcloud.utils.handlers import handle_api_error
from packages.bkapi.jobv3_cloud.shortcuts import get_client_by_username
from pipeline_plugins.base import BasePluginService
from pipeline_plugins.components.collections.sites.open.job.base import JobLogOutputSchema
from pipeline_plugins.components.collections.sites.open.job.ipv6_base import GetJobTargetServerMixin
from pipeline_plugins.components.utils import get_job_instance_url

__group_name__ = _("作业平台(JOB)")

job_handle_api_error = partial(handle_api_error, __group_name__)


class BaseJobLocalContentUploadService(BasePluginService, GetJobTargetServerMixin):
    __need_schedule__ = True
    interval = StaticIntervalGenerator(5)

    reload_outputs = False

    def inputs_format(self):
        return [
            self.InputItem(
                name=_("生成文件名[后缀]"),
                key="local_name",
                type="string",
                schema=StringItemSchema(description=_("生成文件名")),
            ),
            self.InputItem(
                name=_("文本内容"),
                key="local_content",
                type="string",
                schema=StringItemSchema(description=_("文本内容")),
            ),
            self.InputItem(
                name=_("目标IP"),
                key="job_ip_list",
                type="string",
                schema=StringItemSchema(
                    description=_("IP必须填写【管控区域ID:IP】或者【IP】格式之一，多个用换行分隔；【IP】格式需要保证所填写的内网IP在配置平台(CMDB)的该业务中是唯一的")
                ),
            ),
            self.InputItem(
                name=_("目标账户"),
                key="file_account",
                type="string",
                schema=StringItemSchema(description=_("请输入在蓝鲸作业平台上注册的账户名")),
            ),
            self.InputItem(
                name=_("目标路径"),
                key="file_path",
                type="string",
                schema=StringItemSchema(description=_("目标路径")),
            ),
            self.InputItem(
                name=_("是否允许跨业务"),
                key="job_across_biz",
                type="boolean",
                schema=BooleanItemSchema(description=_("是否允许跨业务，如果允许，源文件IP格式需为【管控区域ID:IP】")),
            ),
        ]

    def outputs_format(self):
        return super(BaseJobLocalContentUploadService, self).outputs_format() + [
            self.OutputItem(
                name=_("JOB全局变量"),
                key="log_outputs",
                type="object",
                schema=JobLogOutputSchema(description=_("兼容旧模板的保留字段，文本上传不提取日志变量")),
            ),
            self.OutputItem(
                name=_("JOB任务ID"),
                key="job_inst_id",
                type="int",
                schema=IntItemSchema(description=_("提交的任务在 JOB 平台的实例 ID")),
            ),
            self.OutputItem(
                name=_("JOB任务链接"),
                key="job_inst_url",
                type="string",
                schema=StringItemSchema(description=_("提交的任务在 JOB 平台的 URL")),
            ),
            self.OutputItem(
                name=_("JOB 任务名称"),
                key="job_inst_name",
                type="string",
                schema=StringItemSchema(description=_("提交的任务在 JOB 平台的实例名称")),
            ),
        ]

    def get_ip_list(self, data, executor, biz_cc_id, tenant_id):
        across_biz = data.get_one_of_inputs("job_across_biz", False)
        original_ip_list = data.get_one_of_inputs("job_ip_list")
        # 获取 IP
        clean_result, target_server = self.get_target_server(
            tenant_id,
            executor,
            biz_cc_id,
            data,
            original_ip_list,
            self.logger,
            False,
            is_across=across_biz,
        )
        return clean_result, target_server

    def get_job_kwargs(self, biz_cc_id, data, target_server):
        job_kwargs = {
            "bk_scope_type": JobBizScopeType.BIZ.value,
            "bk_scope_id": str(biz_cc_id),
            "bk_biz_id": biz_cc_id,
            "account_alias": data.get_one_of_inputs("file_account").strip(),
            "file_target_path": data.get_one_of_inputs("file_path"),
            "file_list": [
                {
                    "file_name": data.get_one_of_inputs("local_name"),
                    "content": base64.b64encode(data.get_one_of_inputs("local_content").encode("utf-8")).decode(
                        "utf-8"
                    ),
                }
            ],
            "target_server": target_server,
        }
        return job_kwargs

    def plugin_execute(self, data, parent_data):
        executor = parent_data.inputs.executor
        tenant_id = parent_data.inputs.tenant_id
        biz_cc_id = parent_data.inputs.biz_cc_id
        client = get_client_by_username(executor, stage=settings.BK_APIGW_STAGE_NAME)

        result, target_server = self.get_ip_list(data, executor, biz_cc_id, tenant_id)
        if not result:
            data.outputs.ex_data = "ip查询失败，请检查ip配置是否正常"
            return False
        job_kwargs = self.get_job_kwargs(biz_cc_id, data, target_server)

        job_result = client.api.push_config_file(job_kwargs, headers={"X-Bk-Tenant-Id": tenant_id})
        self.logger.info("job_result: {result}, job_kwargs: {kwargs}".format(result=job_result, kwargs=job_kwargs))

        if job_result["result"]:
            job_instance_id = job_result["data"]["job_instance_id"]
            data.outputs.job_inst_id = job_instance_id
            data.outputs.job_inst_name = job_result["data"]["job_instance_name"]
            data.outputs.job_inst_url = get_job_instance_url(biz_cc_id, job_instance_id)
            return True
        else:
            message = job_handle_api_error("jobv3.push_config_file", job_kwargs, job_result, tenant_id=tenant_id)
            self.logger.error(message)
            data.outputs.ex_data = message
            return False

    def plugin_schedule(self, data, parent_data, callback_data=None):
        client = get_client_by_username(parent_data.get_one_of_inputs("executor"), stage=settings.BK_APIGW_STAGE_NAME)
        biz_cc_id = parent_data.get_one_of_inputs("biz_cc_id")
        tenant_id = parent_data.get_one_of_inputs("tenant_id")
        get_job_instance_log_kwargs = {
            "bk_scope_type": JobBizScopeType.BIZ.value,
            "bk_scope_id": str(biz_cc_id),
            "bk_biz_id": biz_cc_id,
            "job_instance_id": data.outputs.job_inst_id,
        }
        get_job_instance_log_return = client.api.get_job_instance_status(
            get_job_instance_log_kwargs, headers={"X-Bk-Tenant-Id": tenant_id}
        )
        if not get_job_instance_log_return["result"]:
            err_message = handle_api_error(
                "JOB",
                "jobv3.get_job_instance_status",
                get_job_instance_log_kwargs,
                get_job_instance_log_return,
                tenant_id=tenant_id,
            )
            data.set_outputs("ex_data", err_message)
            return False
        else:
            job_status = get_job_instance_log_return["data"]["job_instance"]["status"]
            if job_status == 3:
                self.finish_schedule()
                return True
            elif job_status > 3:
                err_message = handle_api_error(
                    "JOB",
                    "jobv3.get_job_instance_status",
                    get_job_instance_log_kwargs,
                    get_job_instance_log_return,
                    tenant_id=tenant_id,
                )
                data.set_outputs("ex_data", err_message)
                return False

        # 任务仍在运行，继续轮询，返回 True 表示当前无错误
        return True
