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

import logging
import typing
from collections import defaultdict
from copy import deepcopy
from typing import Any, Dict, List, Optional

from django.apps import apps
from django.utils.translation import gettext_lazy as _
from pipeline.core import constants as pipeline_constants
from pipeline.engine import states as pipeline_states
from pipeline.engine.utils import calculate_elapsed_time
from pipeline.exceptions import PipelineException

from gcloud.constants import TaskExtraStatus
from gcloud.utils.dates import format_datetime
from pipeline_web.parser.validator import validate_web_pipeline_tree
from pipeline_web.preview_base import PipelineTemplateWebPreviewer

logger = logging.getLogger("root")

RESERVED_EXECUTOR_PROXY_KEY = "__executor_proxy"


def _format_status_time(status_tree):
    status_tree.setdefault("children", {})
    status_tree.pop("created_time", "")
    started_time = status_tree.pop("started_time", None)
    archived_time = status_tree.pop("archived_time", None)

    if "elapsed_time" not in status_tree:
        status_tree["elapsed_time"] = calculate_elapsed_time(started_time, archived_time)

    status_tree["start_time"] = format_datetime(started_time) if started_time else None
    status_tree["finish_time"] = format_datetime(archived_time) if archived_time else None


def format_pipeline_status(status_tree):
    """
    @summary: 转换通过 pipeline api 获取的任务状态格式
    @return:
    """
    _format_status_time(status_tree)
    child_status = set()
    # engine v1 v2 响应保持一致
    if ("error_ignorable" in status_tree) and ("error_ignored" not in status_tree):
        status_tree["error_ignored"] = status_tree["error_ignorable"]

    for identifier_code, child_tree in list(status_tree["children"].items()):
        format_pipeline_status(child_tree)
        child_status.add(child_tree["state"])

    if status_tree["state"] == pipeline_states.BLOCKED:
        if pipeline_states.RUNNING in child_status:
            status_tree["state"] = pipeline_states.RUNNING
        elif pipeline_states.FAILED in child_status:
            status_tree["state"] = pipeline_states.FAILED
        elif pipeline_states.SUSPENDED in child_status or TaskExtraStatus.NODE_SUSPENDED.value in child_status:
            status_tree["state"] = TaskExtraStatus.NODE_SUSPENDED.value
        # 子流程 BLOCKED 状态表示子节点失败
        elif not child_status:
            status_tree["state"] = pipeline_states.FAILED


def find_nodes_from_pipeline_tree(
    pipeline_tree: typing.Dict[str, typing.Any], codes: typing.Iterable[str]
) -> typing.Dict[str, typing.List[typing.Dict[str, typing.Any]]]:
    """
    在 pipeline tree 查找指定的 Component codes
    :param pipeline_tree:
    :param codes:
    :return:
    """
    # 转 set 去重，提高 in 查找效率
    codes: typing.Set[str] = set(codes)
    node_infos_gby_code: typing.Dict[str, typing.List[typing.Dict[str, typing.Any]]] = defaultdict(list)
    if not codes:
        raise ValueError("Empty codes")
    for act_id, act in pipeline_tree[pipeline_constants.PE.activities].items():
        if act["type"] == pipeline_constants.PE.SubProcess:
            # 非独立子流程继续递归查找
            child_node_infos_gby_code: typing.Dict[str, typing.List[typing.Dict[str, typing.Any]]] = (
                find_nodes_from_pipeline_tree(act[pipeline_constants.PE.pipeline], codes)
            )
            # 子树查找结果同父流程合并
            for code in codes:
                node_infos_gby_code[code].extend(child_node_infos_gby_code.get(code) or [])
        elif act["type"] == pipeline_constants.PE.ServiceActivity:
            code_or_none: typing.Optional[str] = act.get(pipeline_constants.PE.component, {}).get(
                pipeline_constants.PE.code
            )
            if code_or_none and code_or_none in codes:
                # 使用 Dict 结构，便于后续扩展更多需要的字段
                node_infos_gby_code[code_or_none].append({"act_id": act_id})
    return node_infos_gby_code


def add_node_name_to_status_tree(pipeline_tree, status_tree_children):
    for node_id, status in status_tree_children.items():
        status["name"] = pipeline_tree.get("activities", {}).get(node_id, {}).get("name", "")
        children = status.get("children", {})
        add_node_name_to_status_tree(pipeline_tree.get("activities", {}).get(node_id, {}).get("pipeline", {}), children)


def extract_nodes_by_statuses(status_tree: Dict, statuses: Optional[List[str]] = None) -> List[str]:
    """
    在状态树中获取指定状态的节点 ID 列表
    :param status_tree:
    :param statuses: 为空取任意状态
    :return:
    """
    nodes: List[str] = []
    for node_id, status in status_tree["children"].items():
        if not statuses or status["state"] in statuses:
            nodes.append(node_id)
            nodes += extract_nodes_by_statuses(status, statuses)
    return nodes


def get_failed_nodes_info(root_pipeline_id, failed_node_ids):
    info = {failed_node_id: {} for failed_node_id in failed_node_ids}

    for node_id, auto_retry_info in fetch_node_id__auto_retry_info_map(root_pipeline_id, failed_node_ids).items():
        info[node_id].update(auto_retry_info)

    return info


def fetch_node_id__auto_retry_info_map(root_pipeline_id, node_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """获取指定节点ID列表的自动重试配置信息"""
    node_id__auto_retry_info_map: Dict[str, Dict[str, Any]] = {}
    AutoRetryNodeStrategy = apps.get_model("taskflow3", "AutoRetryNodeStrategy")
    strategy_info = AutoRetryNodeStrategy.objects.filter(
        root_pipeline_id=root_pipeline_id, node_id__in=node_ids
    ).values("node_id", "retry_times", "max_retry_times")

    for strategy in strategy_info:
        node_id__auto_retry_info_map[strategy["node_id"]] = {
            "node_id": strategy["node_id"],
            "auto_retry_times": strategy["retry_times"],
            "max_auto_retry_times": strategy["max_retry_times"],
        }
    return node_id__auto_retry_info_map


def parse_node_timeout_configs(pipeline_tree: dict) -> list:
    configs = []
    for act_id, act in pipeline_tree[pipeline_constants.PE.activities].items():
        if act["type"] == pipeline_constants.PE.SubProcess:
            result = parse_node_timeout_configs(act[pipeline_constants.PE.pipeline])
            if not result["result"]:
                return result
            configs.extend(result["data"])
        elif act["type"] == pipeline_constants.PE.ServiceActivity:
            timeout_config = act.get("timeout_config", {})
            enable = timeout_config.get("enable")
            if not enable:
                continue
            timeout_seconds = timeout_config.get("seconds")
            action = timeout_config.get("action")
            if not timeout_seconds or not isinstance(timeout_seconds, int):
                message = _(
                    f"节点执行失败: 节点[ID: {act_id}]配置了非法的超时时间: {timeout_seconds}, 请修改配置后重试 | parse_node_timeout_configs"
                )
                logger.error(message)
                # 对于不符合格式要求的情况，则不设置对应超时时间
                continue
            configs.append({"action": action, "node_id": act_id, "timeout": timeout_seconds})
    return {"result": True, "data": configs, "message": ""}


def validate_executor_proxy(
    pipeline_tree: Optional[dict],
    username: str,
    template_pipeline_tree: Optional[dict] = None,
) -> None:
    """
    校验流程树中节点的 executor_proxy 配置与内部保留字段。

    规则：
    1. 节点 component.data 与 component.inputs 中不允许直接携带 __executor_proxy。
    2. 节点 executor_proxy 仅允许为空、等于当前操作人 username，或与模板原配置一致（且节点类型与插件 code 未变更）。
    """
    if not isinstance(pipeline_tree, dict):
        return

    activities = pipeline_tree.get(pipeline_constants.PE.activities)
    if not isinstance(activities, dict):
        return

    template_activities = (
        template_pipeline_tree.get(pipeline_constants.PE.activities)
        if isinstance(template_pipeline_tree, dict)
        else None
    )
    if not isinstance(template_activities, dict):
        template_activities = {}

    for act_id, act in activities.items():
        if not isinstance(act, dict):
            continue

        component = act.get(pipeline_constants.PE.component)
        if isinstance(component, dict):
            comp_data = component.get("data")
            comp_inputs = component.get("inputs")
            if (isinstance(comp_data, dict) and RESERVED_EXECUTOR_PROXY_KEY in comp_data) or (
                isinstance(comp_inputs, dict) and RESERVED_EXECUTOR_PROXY_KEY in comp_inputs
            ):
                raise PipelineException(
                    _("节点[ID: {act_id}]参数包含内部保留字段 {key}").format(
                        act_id=act_id, key=RESERVED_EXECUTOR_PROXY_KEY
                    )
                )

        template_act = template_activities.get(act_id)
        executor_proxy = act.get("executor_proxy")
        if executor_proxy:
            if not isinstance(executor_proxy, str):
                raise PipelineException(_("节点[ID: {act_id}]执行代理人格式不正确").format(act_id=act_id))
            if executor_proxy != username:
                template_proxy = template_act.get("executor_proxy") if isinstance(template_act, dict) else None
                if not isinstance(template_act, dict) or executor_proxy != template_proxy:
                    raise PipelineException(
                        _("节点[ID: {act_id}]执行代理人仅可设置为本人或保持模板原有配置").format(act_id=act_id)
                    )
                act_code = component.get(pipeline_constants.PE.code) if isinstance(component, dict) else None
                template_component = template_act.get(pipeline_constants.PE.component)
                template_code = (
                    template_component.get(pipeline_constants.PE.code) if isinstance(template_component, dict) else None
                )
                if (
                    act.get(pipeline_constants.PE.type) != template_act.get(pipeline_constants.PE.type)
                    or act_code != template_code
                ):
                    raise PipelineException(
                        _("节点[ID: {act_id}]组件配置已变更，执行代理人仅可设置为本人").format(act_id=act_id)
                    )

        if act.get(pipeline_constants.PE.type) == pipeline_constants.PE.SubProcess and isinstance(
            act.get(pipeline_constants.PE.pipeline), dict
        ):
            template_sub_pipeline = (
                template_act.get(pipeline_constants.PE.pipeline) if isinstance(template_act, dict) else None
            )
            validate_executor_proxy(
                act[pipeline_constants.PE.pipeline],
                username,
                template_pipeline_tree=template_sub_pipeline,
            )

        if isinstance(component, dict):
            comp_data = component.get("data")
            if isinstance(comp_data, dict):
                subproc_field = comp_data.get("subprocess")
                if isinstance(subproc_field, dict):
                    subproc_value = subproc_field.get("value")
                    if isinstance(subproc_value, dict) and isinstance(
                        subproc_value.get(pipeline_constants.PE.pipeline), dict
                    ):
                        template_sub_pipeline = None
                        if isinstance(template_act, dict):
                            tmpl_comp = template_act.get(pipeline_constants.PE.component)
                            if isinstance(tmpl_comp, dict) and isinstance(tmpl_comp.get("data"), dict):
                                tmpl_subproc = tmpl_comp["data"].get("subprocess")
                                if isinstance(tmpl_subproc, dict) and isinstance(tmpl_subproc.get("value"), dict):
                                    template_sub_pipeline = tmpl_subproc["value"].get(pipeline_constants.PE.pipeline)
                        validate_executor_proxy(
                            subproc_value[pipeline_constants.PE.pipeline],
                            username,
                            template_pipeline_tree=template_sub_pipeline,
                        )


def build_pipeline_tree_from_template(
    template,
    submitted_tree: Optional[dict],
    username: str,
    *,
    extra_constants: Optional[dict] = None,
    validate_web_tree: bool = True,
) -> dict:
    """
    以已保存模板的流程树为基准重建任务/周期任务执行树。

    仅接受模板中已定义的节点（可选节点允许剔除）以及模板中已定义的可见常量取值，
    避免客户端提交的树偏离模板结构或节点配置。
    """
    if not template or (
        not getattr(template, "pipeline_template_id", None) and not getattr(template, "pipeline_template", None)
    ):
        raise PipelineException(_("关联模板数据异常"))

    try:
        if callable(getattr(template, "get_pipeline_tree_by_version", None)):
            origin_template_tree = template.get_pipeline_tree_by_version()
        else:
            origin_template_tree = template.pipeline_tree
    except Exception as e:
        raise PipelineException(_("获取模板流程树失败: {error}").format(error=e))

    pe = pipeline_constants.PE
    if (
        not isinstance(origin_template_tree, dict)
        or not isinstance(origin_template_tree.get(pe.activities), dict)
        or not origin_template_tree[pe.activities]
    ):
        raise PipelineException(_("模板流程树缺少有效任务节点"))

    if (
        not isinstance(submitted_tree, dict)
        or not isinstance(submitted_tree.get(pe.activities), dict)
        or not submitted_tree[pe.activities]
    ):
        raise PipelineException(_("流程树缺少有效任务节点"))

    validate_executor_proxy(submitted_tree, username, template_pipeline_tree=origin_template_tree)

    template_tree = deepcopy(origin_template_tree)
    template_activities = template_tree[pe.activities]
    submitted_activities = submitted_tree[pe.activities]

    extra_activity_ids = [act_id for act_id in submitted_activities if act_id not in template_activities]
    if extra_activity_ids:
        raise PipelineException(_("流程树包含不属于模板的节点: {nodes}").format(nodes=", ".join(extra_activity_ids)))

    exclude_task_nodes_id = []
    for act_id, act in template_activities.items():
        if act_id not in submitted_activities:
            if not act.get("optional"):
                raise PipelineException(_("非可选节点[{act_id}]不可跳过").format(act_id=act_id))
            exclude_task_nodes_id.append(act_id)

    if exclude_task_nodes_id:
        try:
            PipelineTemplateWebPreviewer.preview_pipeline_tree_exclude_task_nodes(template_tree, exclude_task_nodes_id)
        except Exception as e:
            raise PipelineException(_("根据模板构建任务流程树失败: {error}").format(error=e))

    if not template_tree.get(pe.activities):
        raise PipelineException(_("任务流程树缺少有效任务节点"))

    submitted_constants = submitted_tree.get(pe.constants)
    if not isinstance(submitted_constants, dict):
        submitted_constants = {}
    override_constants = extra_constants if isinstance(extra_constants, dict) else {}

    for key, constant in template_tree.get(pe.constants, {}).items():
        if not isinstance(constant, dict):
            continue
        if constant.get("is_meta") and "meta" not in constant:
            constant["meta"] = deepcopy(constant)
            if isinstance(constant.get("value"), dict):
                if set(constant["value"].keys()) == {
                    "value",
                    "text",
                    "text_not_selected",
                    "value_not_selected",
                }:
                    constant["value"] = constant["value"]["value"]
                else:
                    default_val = constant["value"].get("default")
                    if default_val is None:
                        default_val = constant["value"].get("default_text", "")
                    if (
                        constant.get("custom_type") == "text_value_select"
                        and constant["value"].get("type") == "1"
                        and isinstance(default_val, str)
                    ):
                        default_val = [item.strip() for item in default_val.split(",") if item.strip()]
                    constant["value"] = default_val

        if constant.get("show_type") == "hide" or constant.get("source_type") == "component_outputs":
            continue

        submitted_const = submitted_constants.get(key)
        if isinstance(submitted_const, dict) and "value" in submitted_const:
            submitted_val = submitted_const["value"]
            # 当客户端提交的是未展开的 meta 字典且与模板原始 meta 相同，保留已规范化的默认值
            if not (
                constant.get("is_meta")
                and isinstance(submitted_val, dict)
                and submitted_val == constant.get("meta", {}).get("value")
            ):
                constant["value"] = deepcopy(submitted_val)

        if key in override_constants:
            constant["value"] = deepcopy(override_constants[key])

    if not exclude_task_nodes_id:
        # 未剔除节点时不需要改写拓扑，但仍须按最终入参清理未引用的模板变量。
        try:
            PipelineTemplateWebPreviewer.remove_useless_constants(exclude_task_nodes_id, template_tree)
        except Exception as e:
            raise PipelineException(_("根据模板构建任务流程树失败: {error}").format(error=e)) from e

    if validate_web_tree:
        validate_web_pipeline_tree(template_tree)
    validate_executor_proxy(template_tree, username, template_pipeline_tree=origin_template_tree)

    return template_tree
