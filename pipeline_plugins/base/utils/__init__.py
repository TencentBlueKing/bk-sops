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

# 明确支持跨业务执行的标准插件 code 列表
CROSS_BIZ_PLUGIN_CODES = frozenset(
    {
        "all_biz_job_fast_execute_script",
        "all_biz_job_fast_push_file",
        "all_biz_execute_job_plan",
    }
)


def get_task_biz_cc_id(data, parent_data):
    """获取任务所属业务 ID，优先读取父流程上下文中的 biz_cc_id。"""
    task_biz_cc_id = parent_data.get_one_of_inputs("biz_cc_id") if parent_data is not None else None
    if task_biz_cc_id not in (None, ""):
        return task_biz_cc_id
    return data.get_one_of_inputs("biz_cc_id") if data is not None else None
