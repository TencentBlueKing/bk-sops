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

from django.utils.translation import gettext_lazy as _


def get_task_biz_cc_id(data, parent_data):
    """取任务所属的业务 ID，并拒绝节点级 biz_cc_id 偏离该业务。

    插件历史上允许用节点输入覆盖 biz_cc_id，节点输入可由流程编辑者改成任意业务，
    叠加执行代理后构成跨业务的混淆代理人(SOPS-17)。任务的业务以 parent_data 为准。

    Returns:
        (biz_cc_id, error_message)：error_message 非空时插件应直接失败。
    """
    task_biz_cc_id = parent_data.inputs.biz_cc_id
    node_biz_cc_id = data.get_one_of_inputs("biz_cc_id", task_biz_cc_id)
    if str(node_biz_cc_id) != str(task_biz_cc_id):
        return None, _("节点业务 ID 与任务所属业务不一致，已拒绝执行")
    return task_biz_cc_id, None
