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
specific lan
"""
import logging
from copy import deepcopy

from django.apps import apps
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from pipeline_web.scheme_import import resolve_scheme

from ...common_template.models import CommonTemplate
from ...constants import SYSTEM_TENANT_ID, TENANT_MODE_GLOBAL, TENANT_MODE_SINGLE
from ..utils import replace_biz_id_value
from .template_manager import TemplateManager

logger = logging.getLogger("root")


class TemplateImporter:
    def __init__(self, template_model_cls):
        self.template_model_cls = template_model_cls

    def import_template(
        self, operator: str, template_data: list, project_id: str, bk_biz_id: int = None, tenant_id: str = None
    ) -> dict:
        """
        以 operator 的身份来导入若干个模板

        :param operator: 操作者
        :type operator: str
        :param template_data: [
            {
                "override_template_id": "要覆盖的模板的主键ID",
                "refer_template_config": "dict[template_id, template_type], 要引用的模版的配置",
                "name": "模板名",
                "pipeline_tree": "dict, 模板 pipeline tree",
                "description": "模板描述"，
                "template_kwargs": "dict, 模板创建关键字参数",
                "id": "str, 模板临时唯一 ID"
            }
        ]
        :type template_data: list
        :param project_id: 项目ID
        :type project_id: str
        :param bk_biz_id: 导入业务ID，公共流程为None
        :type bk_biz_id: int
        :return: [description]
        :rtype: dict
        """
        manager = TemplateManager(template_model_cls=self.template_model_cls)
        import_result = []
        imported = {}
        file_ids = {td["id"] for td in template_data}
        with transaction.atomic():
            for td in template_data:
                override_template_id = td["override_template_id"]
                refer_template_config = td["refer_template_config"]
                pipeline_tree = td["pipeline_tree"]

                if bk_biz_id:
                    replace_biz_id_value(pipeline_tree, bk_biz_id)

                if override_template_id and refer_template_config:
                    message = _("同一个流程不能同时覆盖和复用")
                    import_result.append({"result": False, "data": "", "message": message, "verbose_message": message})
                    continue
                template = None
                if override_template_id or refer_template_config:
                    template_id = override_template_id or refer_template_config["template_id"]
                    try:
                        if (
                            refer_template_config
                            and self.template_model_cls is apps.get_model("tasktmpl3", "TaskTemplate")
                            and refer_template_config["template_type"] == "common"
                        ):
                            # 公共子流程可共享，但仍需校验目标项目的使用范围。
                            project_tenant = tenant_id
                            if project_tenant is None:
                                from gcloud.core.models import Project

                                project_tenant = Project.objects.get(id=project_id).tenant_id
                            template = CommonTemplate.objects.tenant_get(project_tenant, id=template_id)
                            result = CommonTemplate.objects.check_template_project_scope(str(project_id), template)
                            if not result["result"]:
                                raise ValueError(f"流程导入失败，{result['message']}")
                        elif self.template_model_cls is CommonTemplate and tenant_id is not None:
                            queryset = (
                                CommonTemplate.objects.writable_by(tenant_id)
                                if override_template_id
                                else CommonTemplate.objects.visible_to(tenant_id)
                            )
                            template = queryset.get(id=template_id)
                        else:
                            query_filters = {"id": template_id, "is_deleted": False}
                            if self.template_model_cls is not CommonTemplate:
                                if project_id is not None:
                                    query_filters["project_id"] = project_id
                                if tenant_id is not None:
                                    query_filters["project__tenant_id"] = tenant_id
                            template = self.template_model_cls.objects.get(**query_filters)
                    except (self.template_model_cls.DoesNotExist, CommonTemplate.DoesNotExist, ValueError) as e:
                        message = _(
                            f"流程导入失败: 文件解析异常, [ID: {template_id}]的流程不存在. 请修复后重试或联系管理员处理. "
                            f"错误内容: {e} | import_template"
                        )
                        logger.error(message)
                        import_result.append(
                            {
                                "result": False,
                                "data": "",
                                "message": message,
                                "verbose_message": e,
                            }
                        )
                        continue

                if refer_template_config:
                    imported[td["id"]] = (template, pipeline_tree["activities"])
                    import_result.append(
                        {"result": True, "data": None, "message": "success", "verbose_message": "success"}
                    )
                    continue

                try:
                    result = self._save_template(manager, td, template, operator, tenant_id, imported, file_ids)
                except ValueError as exc:
                    result = {"result": False, "data": "", "message": str(exc), "verbose_message": str(exc)}
                if result["result"]:
                    imported[td["id"]] = (result["data"], None)
                import_result.append(result)

        return {"result": True, "data": import_result, "message": "success", "verbose_message": "success"}

    @transaction.atomic
    def _save_template(self, manager, td, template, operator, tenant_id, imported, file_ids):
        """父流程保存失败时一并回滚关联的方案，不影响其他已成功导入的流程。"""
        tree = td["pipeline_tree"]
        self._replace_subprocess_template_info(tree, imported, file_ids)
        kwargs = td.get("template_kwargs", {})
        if self.template_model_cls is CommonTemplate:
            mode = template.tenant_mode if template else kwargs.get("tenant_mode", TENANT_MODE_SINGLE)
            if mode == TENANT_MODE_GLOBAL and (not template or tenant_id != SYSTEM_TENANT_ID):
                raise ValueError(_("仅系统租户可以导入全租户流程"))
            if not template and tenant_id is not None:
                kwargs["tenant_id"] = tenant_id
            extra_info = template.extra_info if template else kwargs.get("extra_info", {})
            CommonTemplate.objects.validate_common_scope(
                tree, tenant_id, mode, extra_info.get("project_scope", ["*"]), kwargs.get("notify_receivers")
            )
        fields = {"name": td["name"], "pipeline_tree": tree, "description": td["description"]}
        if template:
            result = manager.update(template=template, editor=operator, **fields)
        else:
            result = manager.create(creator=operator, template_kwargs=kwargs, **fields)
        if not result["result"]:
            transaction.set_rollback(True)
        return result

    def _replace_subprocess_template_info(self, pipeline_tree, imported, file_ids):
        """按导入顺序绑定实际子流程。引用已有流程时保留其定义和父流程填写的可见输入。"""
        for act in pipeline_tree["activities"].values():
            if act["type"] != "SubProcess":
                continue
            key = act["template_id"]
            if (
                self.template_model_cls is CommonTemplate
                and key not in file_ids
                and str(key).isdecimal()
                and "schemes" not in act
            ):
                # 已有公共子流程由 validate_common_scope 校验租户和可用范围。
                continue
            if key not in imported:
                raise ValueError(_("找不到已导入的子流程 {}").format(key))
            child, reuse_source = imported[key]
            act["template_id"] = child.pk
            act["version"] = child.version
            if isinstance(child, CommonTemplate):
                act["template_source"] = "common"
            else:
                act.pop("template_source", None)
            if reuse_source is not None:
                target = child.pipeline_tree["constants"]
                if isinstance(child, CommonTemplate):
                    inputs = act.get("constants", {})
                    act["constants"] = deepcopy(target)
                    for key, constant in act["constants"].items():
                        if (
                            constant.get("show_type") == "show"
                            and constant.get("source_type") != "component_outputs"
                            and "value" in inputs.get(key, {})
                        ):
                            constant["value"] = deepcopy(inputs[key]["value"])
                else:
                    for key, constant in act["constants"].items():
                        constant["source_info"] = target.get(key, {}).get("source_info", {})
            if "schemes" in act:
                act["scheme_id_list"] = [
                    resolve_scheme(child.pipeline_template, scheme["name"], scheme["nodes"], reuse_source=reuse_source)
                    for scheme in act.pop("schemes")
                ]
