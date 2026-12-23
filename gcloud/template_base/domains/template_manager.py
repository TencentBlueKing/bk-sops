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
import traceback

from django.utils.translation import gettext_lazy as _
from pipeline.exceptions import PipelineException
from pipeline.models import PipelineTemplate, TemplateRelationship

from gcloud.constants import COMMON, PROJECT, TEMPLATE_NODE_NAME_MAX_LENGTH
from gcloud.taskflow3.utils import validate_executor_proxy
from gcloud.template_base.utils import replace_template_id
from gcloud.utils.strings import standardize_name, standardize_pipeline_node_name
from pipeline_web.core.models import NodeInTemplate
from pipeline_web.parser.clean import PipelineWebTreeCleaner
from pipeline_web.parser.validator import validate_web_pipeline_tree

logger = logging.getLogger("root")


class TemplateManager:
    def __init__(self, template_model_cls):
        self.template_model_cls = template_model_cls

    def create_pipeline(
        self,
        name: str,
        creator: str,
        pipeline_tree: dict,
        description: str = "",
    ) -> dict:
        """
        创建 pipeline 层模板

        :param name: 模板名
        :type name: str
        :param creator: 创建者
        :type creator: str
        :param pipeline_tree: 模板数据
        :type pipeline_tree: dict
        :param description: 模板描述, defaults to ""
        :type description: str, optional
        :return: [description]
        :rtype: dict
        """
        name = standardize_name(name, TEMPLATE_NODE_NAME_MAX_LENGTH)
        standardize_pipeline_node_name(pipeline_tree)

        try:
            validate_web_pipeline_tree(pipeline_tree)
            validate_executor_proxy(pipeline_tree, creator)
        except PipelineException as e:
            message = _(f"保存流程失败: 流程树合法性校验失败, 请检查流程. 失败原因: {e} | create_pipeline")
            logger.error(message)
            return {
                "result": False,
                "data": None,
                "message": message,
                "verbose_message": _(f"保存流程失败: 流程树合法性校验失败, 请检查流程. 失败原因: {traceback.format_exc()} | create_pipeline"),
            }

        create_template_kwargs = {
            "name": name,
            "creator": creator,
            "pipeline_tree": pipeline_tree,
            "description": description,
        }
        try:
            pipeline_template = self.template_model_cls.objects.create_pipeline_template(**create_template_kwargs)
        except Exception as e:
            message = _(f"保存流程失败: 创建Pipeline流程失败, 请检查流程. 创建参数[{create_template_kwargs}], 失败原因: [{e}] | create_pipeline")
            logger.error(message)
            return {
                "result": False,
                "data": None,
                "message": message,
                "verbose_message": _(
                    f"保存流程失败: 创建Pipeline流程失败, 请检查流程. "
                    f"创建参数[{create_template_kwargs}], 失败原因: [{traceback.format_exc()}] | create_pipeline"
                ),
            }

        return {"result": True, "data": pipeline_template, "message": "success", "verbose_message": "success"}

    def create(
        self,
        name: str,
        creator: str,
        pipeline_tree: dict,
        template_kwargs: dict,
        description: str = "",
    ) -> dict:
        """
        创建 template 层模板

        :param name: 模板名
        :type name: str
        :param creator: 创建者
        :type creator: str
        :param pipeline_tree: 模板数据
        :type pipeline_tree: dict
        :param template_kwargs: template 层参数
        :type template_kwargs: dict
        :param description: 描述, defaults to ""
        :type description: str, optional
        :return: [description]
        :rtype: dict
        """
        create_result = self.create_pipeline(
            name=name, creator=creator, pipeline_tree=pipeline_tree, description=description
        )
        if not create_result["result"]:
            return create_result

        template_kwargs["pipeline_template_id"] = create_result["data"].template_id
        try:
            template = self.template_model_cls.objects.create(**template_kwargs)
        except Exception as e:
            message = _(f"保存流程失败: 创建模板失败, 请检查流程. 创建参数[{template_kwargs}], 失败原因: [{e}] | create")
            logger.error(message)
            return {
                "result": False,
                "data": None,
                "message": message,
                "verbose_message": _(
                    f"保存流程失败: 创建模板失败, 请检查流程. 创建参数[{template_kwargs}], 失败原因: [{traceback.format_exc()}] | create"
                ),
            }

        return {"result": True, "data": template, "message": "success", "verbose_message": "success"}

    def update_pipeline(
        self,
        pipeline_template: PipelineTemplate,
        editor: str,
        name: str = "",
        pipeline_tree: str = None,
        description: str = "",
    ) -> dict:
        """
        更新 pipeline 层模板

        :param pipeline_template: pipeline 模板对象
        :type pipeline_template: PipelineTemplate
        :param editor: 编辑者
        :type editor: str
        :param name: 模板名, defaults to ""
        :type name: str, optional
        :param pipeline_tree: 模板结构, defaults to None
        :type pipeline_tree: str, optional
        :param description: 模板描述, defaults to ""
        :type description: str, optional
        :return: [description]
        :rtype: dict
        """
        update_kwargs = {"editor": editor}
        if name:
            update_kwargs["name"] = standardize_name(name, TEMPLATE_NODE_NAME_MAX_LENGTH)

        if description:
            update_kwargs["description"] = description

        if pipeline_tree:
            standardize_pipeline_node_name(pipeline_tree)
            old_pipeline_tree = getattr(pipeline_template, "data", None)
            if not isinstance(old_pipeline_tree, dict):
                old_pipeline_tree = None
            try:
                validate_web_pipeline_tree(pipeline_tree)
                validate_executor_proxy(pipeline_tree, editor, template_pipeline_tree=old_pipeline_tree)
            except PipelineException as e:
                message = _(f"保存流程失败: 流程树合法性校验失败, 请检查流程. 失败原因: {e} | update_pipeline")
                logger.error(message)
                return {
                    "result": False,
                    "data": None,
                    "message": message,
                    "verbose_message": _(
                        f"保存流程失败: 流程树合法性校验失败, 请检查流程. 失败原因: {traceback.format_exc()} | update_pipeline"
                    ),
                }

            replace_template_id(self.template_model_cls, pipeline_tree)

            pipeline_web_tree = PipelineWebTreeCleaner(pipeline_tree)
            pipeline_web_tree.clean()
            update_kwargs["structure_data"] = pipeline_tree

            try:
                pipeline_template.update_template(**update_kwargs)
            except Exception as e:
                message = _(f"更新流程失败: 更新Pipeline失败, 请检查流程. 更新参数: [{update_kwargs}], 失败原因: [{e}] | update_pipeline")
                logger.error(message)
                return {
                    "result": False,
                    "data": None,
                    "message": message,
                    "verbose_message": _(
                        f"更新流程失败: 更新Pipeline失败, 请检查流程. 更新参数: [{update_kwargs}], 失败原因: [{traceback.format_exc()}"
                    ),
                }

            # create node in template
            NodeInTemplate.objects.update_nodes_in_template(pipeline_template, pipeline_web_tree.origin_data)
        else:
            for k, v in update_kwargs.items():
                setattr(pipeline_template, k, v)
            pipeline_template.save()

        return {"result": True, "data": pipeline_template, "message": "success", "verbose_message": "success"}

    def update(
        self,
        template: object,
        editor: str,
        name: str = "",
        pipeline_tree: str = None,
        description: str = "",
    ) -> dict:
        """
        更新 template 层模板

        :param template: template 对象
        :type template: object
        :param editor: 编辑者
        :type editor: str
        :param name: 模板名, defaults to ""
        :type name: str, optional
        :param pipeline_tree: 模板结构, defaults to None
        :type pipeline_tree: str, optional
        :param description: 模板描述, defaults to ""
        :type description: str, optional
        :return: [description]
        :rtype: dict
        """
        data = self.update_pipeline(
            pipeline_template=template.pipeline_template,
            editor=editor,
            name=name,
            pipeline_tree=pipeline_tree,
            description=description,
        )
        if not data["result"]:
            return data

        data["data"] = template
        return data

    def can_delete(self, template: object) -> (bool, str):
        """
        检测 template 是否能够删除

        :param self: [description]
        :type self: [type]
        :param str: [description]
        :type str: [type]
        :return: [description]
        :rtype: [type]
        """
        referencer = template.referencer()
        if referencer:
            if any(item["id"] is None for item in referencer):
                return False, _("该流程已被其他租户引用，暂不可删除")
            message = _(
                "流程删除失败: 流程已被其他流程引用[{}], 暂不可删除, 请处理后重试 | can_delete".format(
                    ",".join([f'{item["template_type"]}:{item["id"]}:{item["name"]}' for item in referencer])
                )
            )
            logger.error(message)
            return (
                False,
                message,
            )

        appmaker_referencer = template.referencer_appmaker()
        if appmaker_referencer:
            message = _(
                "流程删除失败: 流程已被其他轻应用引用[{}], 暂不可删除, 请处理后重试 | can_delete".format(
                    ",".join([f'{item["id"]}:{item["name"]}' for item in appmaker_referencer])
                )
            )
            logger.error(message)
            return (
                False,
                message,
            )

        clocked_task_referencer = template.referencer_clocked_task()
        if clocked_task_referencer:
            if any(item["id"] is None for item in clocked_task_referencer):
                return False, _("该流程已被其他租户引用，暂不可删除")
            message = _(
                "流程删除失败: 流程已被其他计划任务引用[{}], 暂不可删除, 请处理后重试 | can_delete".format(
                    ",".join([f'{item["id"]}:{item["name"]}' for item in clocked_task_referencer])
                )
            )
            logger.error(message)
            return (
                False,
                message,
            )

        periodic_task_referencer = template.referencer_periodic_task()
        if periodic_task_referencer:
            if any(item["id"] is None for item in periodic_task_referencer):
                return False, _("该流程已被其他租户引用，暂不可删除")
            message = _(
                "流程删除失败: 流程已被其他周期任务引用[{}], 暂不可删除, 请处理后重试 | can_delete".format(
                    ",".join([f'{item["id"]}:{item["name"]}' for item in periodic_task_referencer])
                )
            )
            logger.error(message)
            return (
                False,
                message,
            )

        return True, ""

    def delete(self, template: object) -> dict:
        """
        删除某个 template

        :param template: template 对象
        :type template: object
        :return: [description]
        :rtype: dict
        """
        can_delete, message = self.can_delete(template)
        if not can_delete:
            return {"result": False, "data": None, "message": message, "verbose_message": message}

        self.template_model_cls.objects.filter(id=template.id).update(is_deleted=True)
        return {"result": True, "data": template, "message": "success", "verbose_message": "success"}

    def templates_for_batch_delete(self, template_ids, tenant_id):
        """权限检查和删除操作使用相同的可写范围。"""
        from gcloud.common_template.models import CommonTemplate

        if self.template_model_cls is CommonTemplate:
            return (
                CommonTemplate.objects.writable_by(tenant_id)
                .select_related("pipeline_template")
                .filter(id__in=template_ids)
            )
        return self.template_model_cls.objects.select_related("pipeline_template").filter(
            id__in=template_ids, is_deleted=False, project__tenant_id=tenant_id
        )

    def batch_delete(self, template_ids: list, tenant_id: str) -> dict:
        """
        批量删除 template

        :param template_ids: template id列表
        :type: list
        :return: [description]
        :rtype: dict
        """
        from gcloud.common_template.models import CommonTemplate

        templates = list(self.templates_for_batch_delete(template_ids, tenant_id))
        template_type = COMMON if self.template_model_cls is CommonTemplate else PROJECT
        deletable = {template.pk for template in templates}
        references = {}
        parents = {}
        for template in templates:
            parents[template.pk] = template.referencer()
            for kind, items in (
                ("appmaker", template.referencer_appmaker()),
                ("clocked_task", template.referencer_clocked_task()),
                ("periodic_task", template.referencer_periodic_task()),
            ):
                if items:
                    references.setdefault(template.pk, {})[kind] = list(items)
                    deletable.discard(template.pk)

        # 只忽略同类型且最终会一起删除的父流程。父流程被拦截时，其子流程也必须保留。
        while True:
            blocked = {
                pk
                for pk in deletable
                if any(ref.get("template_type") != template_type or ref["id"] not in deletable for ref in parents[pk])
            }
            if not blocked:
                break
            deletable -= blocked

        delete_list = []
        not_delete_list = []
        delete_pipeline_template_id_list = []
        for template in templates:
            if template.pk in deletable:
                delete_list.append(template.pk)
                delete_pipeline_template_id_list.append(template.pipeline_template_id)
                continue
            not_delete_list.append(template.pk)
            remaining = [
                ref
                for ref in parents[template.pk]
                if ref.get("template_type") != template_type or ref["id"] not in deletable
            ]
            if remaining:
                references.setdefault(template.pk, {})["template"] = remaining

        # 删除该流程引用的子流程节点的执行方案
        relation_queryset = TemplateRelationship.objects.filter(
            ancestor_template_id__in=delete_pipeline_template_id_list
        )
        for relation in relation_queryset:
            relation.templatescheme_set.clear()

        self.template_model_cls.objects.filter(id__in=delete_list).update(is_deleted=True)
        return {
            "result": True,
            "data": {"success": delete_list, "fail": not_delete_list, "references": references},
            "message": "",
        }
