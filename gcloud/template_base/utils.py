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
import hashlib
import logging
from functools import partial
from typing import Any, Dict, List, Optional, Tuple

import ujson as json
from django.apps import apps
from django.utils.translation import gettext_lazy as _
from pipeline.core.constants import PE

from gcloud import err_code
from gcloud.conf import settings
from gcloud.constants import COMMON, PROJECT, SYSTEM_TENANT_ID, TENANT_MODE_GLOBAL
from gcloud.core import roles

logger = logging.getLogger("root")


def read_encoded_template_data(content):
    try:
        data = json.loads(base64.b64decode(content))
        templates_data = data["template_data"]
        data_digest = data["digest"]
    except Exception:
        message = _("模板解析失败: 文件解析异常, 模板参数缺陷. 请重试或联系管理员处理 | read_encoded_template_data")
        logger.error(message)
        return {"result": False, "message": message, "code": err_code.REQUEST_PARAM_INVALID.code}

    # check the validation of file
    check_digest = partial(check_template_digest, templates_data=templates_data, data_digest=data_digest)

    if not check_digest(salt=settings.TEMPLATE_DATA_SALT):
        if not check_digest(salt=settings.OLD_COMMUNITY_TEMPLATE_DATA_SALT):
            message = _("模板解析失败: 文件解析异常, 模板参数非法. 请重试或联系管理员处理 | read_encoded_template_data")
            logger.error(message)
            return {"result": False, "message": message, "code": err_code.VALIDATION_ERROR.code}

    is_valid, message = validate_template_data_structure(templates_data)
    if not is_valid:
        logger.error(message)
        return {"result": False, "message": message, "code": err_code.VALIDATION_ERROR.code}
    return {"result": True, "data": data, "code": err_code.SUCCESS.code}


def validate_template_data_structure(templates_data):
    try:
        templates = templates_data["template"]
        pipeline_templates = templates_data["pipeline_template_data"]["template"]
    except (KeyError, TypeError):
        return False, _("模板解析失败: 文件缺少流程模板数据. 请重新导出后重试")

    if not isinstance(templates, dict) or not isinstance(pipeline_templates, dict):
        return False, _("模板解析失败: 流程模板数据格式错误. 请重新导出后重试")

    for template_key, template in templates.items():
        if not isinstance(template, dict):
            return False, _("模板解析失败: 流程 [{}] 数据格式错误. 请重新导出后重试").format(template_key)
        template_id = template.get("id", template_key)
        pipeline_template_id = template.get("pipeline_template_str_id")
        if pipeline_template_id is None:
            pipeline_template_id = template.get("pipeline_template_id")
        if pipeline_template_id is None or isinstance(pipeline_template_id, bool):
            return False, _("模板解析失败: 流程 [{}] 缺少关联的流程定义. 请在源环境修复后重新导出").format(template_id)
        pipeline_template_id = str(pipeline_template_id)
        if not pipeline_template_id or pipeline_template_id not in pipeline_templates:
            return False, _("模板解析失败: 流程 [{}] 关联的流程定义不存在. 请在源环境修复后重新导出").format(template_id)
        pipeline_template = pipeline_templates[pipeline_template_id]
        if not isinstance(pipeline_template, dict) or not pipeline_template.get("name"):
            return False, _("模板解析失败: 流程 [{}] 关联的流程定义数据不完整. 请在源环境修复后重新导出").format(template_id)
        template["pipeline_template_str_id"] = pipeline_template_id
    return True, ""


def check_template_digest(templates_data, data_digest, salt):
    data_string = (json.dumps(templates_data, sort_keys=True) + salt).encode("utf-8")
    digest = hashlib.md5(data_string).hexdigest()

    is_data_valid = digest == data_digest
    if not is_data_valid:
        return False
    return True


def read_template_data_file(f):
    return read_encoded_template_data(content=f.read())


def replace_template_id(template_model, pipeline_data, reverse=False):
    activities = pipeline_data[PE.activities]
    for act_id, act in list(activities.items()):
        if act["type"] == PE.SubProcess:
            subprocess_template_model = (
                apps.get_model("template", "CommonTemplate") if act.get("template_source") == COMMON else template_model
            )
            if not reverse:
                act["template_id"] = subprocess_template_model.objects.get(
                    pk=act["template_id"]
                ).pipeline_template.template_id
            else:
                template = subprocess_template_model.objects.get(pipeline_template__template_id=act["template_id"])
                act["template_id"] = str(template.pk)


def inject_template_node_id(pipeline_tree: dict):
    """pipeline_tree需要在unfold_subprocess之后才可递归处理"""
    for act_id, act in pipeline_tree[PE.activities].items():
        act["template_node_id"] = act.get("template_node_id") or act_id
        if act[PE.type] == PE.SubProcess:
            if "pipeline_tree" in act:
                inject_template_node_id(act["pipeline_tree"])
            if "pipeline" in act:
                inject_template_node_id(act["pipeline"])


def inject_original_template_info(pipeline_tree: dict):
    """填充模版信息到子流程"""

    task_template_model = apps.get_model("tasktmpl3", "TaskTemplate")
    common_template_model = apps.get_model("template", "CommonTemplate")

    for act_id, act in pipeline_tree["activities"].items():
        if act["type"] == "SubProcess":
            inject_original_template_info(act["pipeline"])
            pipeline_template_id = act["template_id"]
            # 旧模版数据可能没有template_source字段
            tmpl_model_cls, candidate_tmpl_model_cls = (
                (common_template_model, task_template_model)
                if act.get("template_source") == COMMON
                else (task_template_model, common_template_model)
            )
            template = (
                tmpl_model_cls.objects.filter(pipeline_template_id=pipeline_template_id).first()
                or candidate_tmpl_model_cls.objects.filter(pipeline_template_id=pipeline_template_id).first()
            )
            if not template:
                raise ValueError(f"Template with pipeline_template_id: {pipeline_template_id} not found")

            act["template_source"] = COMMON if isinstance(template, common_template_model) else PROJECT
            act["original_template_id"] = str(template.id)
            act["original_template_version"] = template.version


def _shared_receivers(raw):
    """跨租户只保留能在目标业务重新解析的角色，过滤原项目人员组、指定接收人和固定群。"""
    try:
        receivers = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        receivers = {}
    groups = receivers.get("receiver_group") if isinstance(receivers, dict) else None
    if not isinstance(groups, list):
        groups = []
    return {
        "receiver_group": [group for group in groups if isinstance(group, str) and group in roles.CC_V2_ROLE_MAP],
        "more_receiver": "",
        "extra_info": {},
    }


def filter_shared_notifications(data, tenant_id):
    """处理序列化副本，保留 Web 和导入导出文件原有的字段类型。"""
    if data.get("tenant_mode") != TENANT_MODE_GLOBAL or tenant_id == SYSTEM_TENANT_ID:
        return data
    raw = data.get("notify_receivers")
    safe = _shared_receivers(raw)
    return dict(data, notify_receivers=json.dumps(safe) if isinstance(raw, str) else safe, ai_notify_group={})


def task_notify_receivers(template, tenant_id):
    raw = template.notify_receivers
    if getattr(template, "tenant_mode", None) == TENANT_MODE_GLOBAL and tenant_id != SYSTEM_TENANT_ID:
        return _shared_receivers(raw)
    return json.loads(raw) if isinstance(raw, str) else raw


def is_business_constant(constant):
    return (constant.get("source_tag") or "").endswith((".biz_cc_id", ".bk_biz_id"))


def is_variable_reference(constant):
    value = constant.get("value")
    return constant.get("hook") or (isinstance(value, str) and value.startswith("${"))


def can_set_template_input(template, constant):
    """共享流程的隐藏业务字段只能由服务端绑定，不能先被外部传值覆盖。"""
    return (
        getattr(template, "tenant_mode", None) != TENANT_MODE_GLOBAL
        or constant.get("show_type") == "show"
        or not is_business_constant(constant)
    )


def bind_shared_business(pipeline_tree: dict, bk_biz_id: int, *, supplied=()):
    """执行时只绑定固定业务 ID，保留模板定义的引用和显式填写的可见参数。"""
    for act in pipeline_tree.get("activities", {}).values():
        if act.get("type") == "SubProcess" and isinstance(act.get("pipeline"), dict):
            bind_shared_business(act["pipeline"], bk_biz_id)
        if act.get("type") != "ServiceActivity":
            continue
        data = act["component"]["data"]
        for key in ("biz_cc_id", "bk_biz_id"):
            field = data.get(key)
            if isinstance(field, dict) and not is_variable_reference(field):
                field["value"] = bk_biz_id
    for key, constant in pipeline_tree.get("constants", {}).items():
        if not is_business_constant(constant) or is_variable_reference(constant):
            continue
        if constant.get("show_type") == "show" and key in supplied:
            continue
        constant["value"] = bk_biz_id


def replace_biz_id_value(pipeline_tree: dict, bk_biz_id: int):
    service_acts = [act for act in pipeline_tree["activities"].values() if act["type"] == "ServiceActivity"]
    for act in service_acts:
        act_info = act["component"]["data"]
        bk_biz_id_field = act_info.get("biz_cc_id") or act_info.get("bk_biz_id")
        if bk_biz_id_field and (not bk_biz_id_field["hook"]):
            bk_biz_id_field["value"] = bk_biz_id

        for constant in pipeline_tree["constants"].values():
            if (
                constant["source_tag"].endswith(".biz_cc_id") or constant["source_tag"].endswith(".bk_biz_id")
            ) and constant["value"]:
                constant["value"] = bk_biz_id


def fill_default_version_to_service_activities(pipeline_tree):
    """
    填充默认版本到 ServiceActivity 类型的节点，避免因导出数据版本丢失导致流程导入后无法正常执行
    :param pipeline_tree:
    :return:
    """
    service_acts = [act for act in pipeline_tree["activities"].values() if act["type"] == "ServiceActivity"]
    for act in service_acts:
        if not act.get("component"):
            continue
        if not act["component"].get("version"):
            act["component"]["version"] = "legacy"


def fetch_templates_info(
    pipeline_template_ids: List,
    fetch_fields: Tuple,
    appointed_template_type: Optional[str] = None,
) -> List[Dict]:
    """
    根据pipeline template id列表获取上层template数据，
    :param pipeline_template_ids: PipelineTemplate id 列表
    :param fetch_fields: 返回的模版包含的字段
    :param appointed_template_type: 搜索的模版类型，common/project/None，None表示不指定类型
    :return: 模版信息列表，不保证返回数据与输入id一一对应
    """

    def get_templates(template_model):
        template_qs = template_model.objects.filter(pipeline_template_id__in=pipeline_template_ids).values(
            *fetch_fields
        )
        template_type = COMMON if template_model.__name__ == "CommonTemplate" else PROJECT
        return [{"template_type": template_type, **template} for template in template_qs]

    task_template_model = apps.get_model("tasktmpl3", "TaskTemplate")
    common_template_model = apps.get_model("template", "CommonTemplate")
    if appointed_template_type:
        templates = get_templates(common_template_model if appointed_template_type == COMMON else task_template_model)
    else:
        task_templates = get_templates(task_template_model)
        common_templates = (
            get_templates(common_template_model) if len(pipeline_template_ids) > len(task_templates) else []
        )
        templates = task_templates + common_templates
    return templates


def format_import_result_to_response_data(import_result: Dict[str, Any]) -> Dict[str, Any]:
    """
    将模板导出结果解析为接口返回数据
    :param import_result:
    :return:
    """
    return {
        "result": import_result["result"],
        "message": import_result["message"],
        "code": import_result["code"],
        "data": import_result["data"],
    }
