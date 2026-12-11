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

import functools
import logging

import ujson as json
from django.http import JsonResponse

from gcloud.contrib.audit.utils import bk_audit_add_event
from gcloud.iam_auth import IAMMeta
from gcloud.utils.strings import check_and_rename_params

logger = logging.getLogger(__name__)

# 统计查询允许由调用方指定的过滤键，均为 analyse_items 中 produce_filter 显式处理或映射的字段。
# 白名单之外（尤其是含 "__" 的跨表 ORM 查找键）一律拒绝，避免任意关联字段进入 filter(**filters)。
ALLOWED_CONDITION_KEYS = frozenset(
    {
        # 前端 admin/statistics 四类统计页的入参
        "project_id",
        "category",
        "create_time",
        "finish_time",
        "order_by",
        "create_method",
        "type",
        "component_code",
        "version",
        # 任务实例维度
        "name",
        "creator",
        "executor",
        "start_time",
        "is_started",
        "is_finished",
        # 流程模板维度
        "creator_name",
        "editor_name",
        "edit_time",
        "edit_finish_time",
        # 轻应用维度
        "template_schema_id",
        "task_template_id",
        "task_template_name",
        # 历史兼容
        "is_remote",
        "topn",
    }
)


def standardize_params(func):
    @functools.wraps(func)
    def wrapper(request):
        bk_audit_add_event(username=request.user.username, action_id=IAMMeta.STATISTICS_VIEW_ACTION)
        params = json.loads(request.body)
        conditions = params.get("conditions", {})
        page_index = int(params.get("pageIndex", 1))
        limit = int(params.get("limit", 10))
        group_by = params.get("group_by", None)
        # 参数校验
        result_dict = check_and_rename_params(conditions, group_by)
        if not result_dict["success"]:
            return JsonResponse({"result": False, "message": result_dict["content"]})
        conditions = result_dict["conditions"]
        group_by = result_dict["group_by"]
        invalid_keys = sorted(set(conditions) - ALLOWED_CONDITION_KEYS)
        if invalid_keys:
            message = "params conditions[%s] contain unsupported keys: %s" % (conditions, invalid_keys)
            logger.warning(message)
            return JsonResponse({"result": False, "message": message})
        # 租户为空时不能"不加条件"：produce_filter 会丢弃空字符串值，等于跨租户查询。
        tenant_id = request.user.tenant_id
        if not tenant_id:
            message = "request user tenant is empty, statistics query is rejected"
            logger.warning(message)
            return JsonResponse({"result": False, "message": message})
        # 过滤参数填写：用户条件只能补充，不能覆盖系统条件。
        # 顺序不能反，否则 conditions 中的同名键会顶掉租户与软删除过滤（SOPS-10）。
        filters = {"is_deleted": False, "project__tenant_id": tenant_id}
        filters.update(conditions)
        filters["is_deleted"] = False
        filters["project__tenant_id"] = tenant_id
        # 根据不同的view_funciton进行不同的处理
        inner_args = (group_by, filters, page_index, limit)
        success, content = func(*inner_args)
        # 统一处理返回逻辑
        if not success:
            return JsonResponse({"result": False, "message": content})
        return JsonResponse({"result": True, "data": content})

    return wrapper
