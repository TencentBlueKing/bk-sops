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
import logging

from django.apps import apps
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from pipeline.exceptions import PipelineException

from gcloud import err_code
from gcloud.constants import SYSTEM_TENANT_ID, TENANT_MODE_CHOICES, TENANT_MODE_GLOBAL, TENANT_MODE_SINGLE
from gcloud.core.utils.sites.open.tenant_tools import get_current_tenant_id
from gcloud.exceptions import FlowExportError
from gcloud.template_base.models import BaseTemplate, BaseTemplateManager
from gcloud.template_base.utils import fill_default_version_to_service_activities, filter_shared_notifications

logger = logging.getLogger("root")


def get_default_project_scope():
    """获取默认的项目范围配置"""
    return {"project_scope": ["*"]}


def _has_executor_proxy(tree):
    from gcloud.taskflow3.utils import validate_executor_proxy

    # 全租户流程没有可以跨租户继承的执行人。复用节点校验，同时检查子流程和内部保留字段。
    try:
        validate_executor_proxy(tree, username="")
    except PipelineException:
        return True
    return False


class CommonTemplateManager(BaseTemplateManager):
    @staticmethod
    def _scope(tenant_id, include_global):
        if not tenant_id:
            return Q(pk__in=[])
        scope = Q(tenant_id=tenant_id, tenant_mode=TENANT_MODE_SINGLE)
        if include_global:
            scope |= Q(tenant_mode=TENANT_MODE_GLOBAL)
        return scope

    def visible_to(self, tenant_id, *, queryset=None, include_global=True):
        """共享只扩展可读范围，不能替代 IAM 鉴权。"""
        qs = self.all() if queryset is None else queryset
        # 业务记录仍在但底层定义已丢失时，不能用于资源枚举、授权或执行。
        return qs.filter(self._scope(tenant_id, include_global), is_deleted=False, pipeline_template__isnull=False)

    def for_task_history(self, tenant_id):
        """历史任务仍可读取已软删除流程的名称和通知配置，租户范围不变。"""
        return self.filter(self._scope(tenant_id, include_global=True))

    def tenant_get(self, tenant_id, **kwargs):
        return self.visible_to(tenant_id).get(**kwargs)

    def writable_by(self, tenant_id, *, queryset=None):
        return self.visible_to(tenant_id, queryset=queryset, include_global=tenant_id == SYSTEM_TENANT_ID)

    def usable_by(self, project, template_id=None, *, pipeline_id=None):
        """以经校验的目标项目为准，同时检查租户和项目使用范围。"""
        lookup = {"pipeline_template_id": pipeline_id} if pipeline_id is not None else {"pk": template_id}
        template = self.tenant_get(project.tenant_id, **lookup)
        if not self.check_template_project_scope(str(project.id), template)["result"]:
            raise self.model.DoesNotExist
        return template

    def validate_subprocess_scope(self, pipeline_tree, tenant_id, tenant_mode, *, project=None):
        """公共父流程的所有子流程均为公共流程，全租户父流程不能引用私有流程。"""
        ids, project_ids = set(), set()
        for act in pipeline_tree.get("activities", {}).values():
            if act.get("type") != "SubProcess":
                continue
            template_id = str(act.get("template_id", ""))
            if not template_id.isdecimal():
                raise ValueError(_("子流程 ID 无效"))
            if project is None or act.get("template_source") == "common":
                ids.add(int(template_id))
            else:
                project_ids.add(int(template_id))

        if project_ids:
            project_model = apps.get_model("tasktmpl3", "TaskTemplate")
            children = project_model.objects.filter(project=project, pk__in=project_ids, is_deleted=False)
            if children.count() != len(project_ids):
                raise ValueError(_("项目子流程不存在或不属于当前项目"))
        if not ids:
            return []
        children = self.visible_to(tenant_id).filter(pk__in=ids)
        if tenant_mode == TENANT_MODE_GLOBAL:
            children = children.filter(tenant_mode=TENANT_MODE_GLOBAL)
        children = list(children.select_related("pipeline_template"))
        if len(children) != len(ids):
            raise ValueError(_("子流程不存在或不属于当前租户，全租户流程只能引用全租户子流程"))
        if project:
            for child in children:
                result = self.check_template_project_scope(str(project.id), child)
                if not result["result"]:
                    raise ValueError(result["message"])
        return children

    @staticmethod
    def has_fixed_chat_group(receivers):
        try:
            if isinstance(receivers, str):
                receivers = json.loads(receivers)
            chat = receivers.get("extra_info", {}).get("bkchat", {})
            return any(chat.get(event) for event in ("success", "fail", "pending_processing"))
        except (AttributeError, ValueError):
            raise ValueError(_("通知接收人配置格式错误"))

    def validate_common_scope(self, pipeline_tree, tenant_id, tenant_mode, project_scope, notify_receivers=None):
        from gcloud.core.models import Project

        if tenant_mode == TENANT_MODE_GLOBAL and project_scope != ["*"]:
            raise ValueError(_("全租户流程的使用范围必须为全部项目"))
        if tenant_mode == TENANT_MODE_GLOBAL and self.has_fixed_chat_group(notify_receivers or {}):
            raise ValueError(_("全租户流程不能配置固定的 BKChat 通知群"))
        if tenant_mode == TENANT_MODE_GLOBAL and _has_executor_proxy(pipeline_tree):
            raise ValueError(_("全租户流程不能设置节点执行代理人"))
        project_scope_set = set(project_scope)
        conflict_details = set()
        subprocess = []
        children = self.validate_subprocess_scope(pipeline_tree, tenant_id, tenant_mode)
        for common_template in children:
            common_scope = common_template.extra_info.get("project_scope", [])
            if common_scope == ["*"]:
                continue
            if project_scope == ["*"]:
                raise ValueError(
                    f"当前流程与子流程 {common_template.pipeline_template.name} 的可见范围存在冲突，"
                    f"当前流程允许所有项目可见，请遵循父流程的可见范围不能超出子流程的规则"
                )
            if not project_scope_set.issubset(set(common_scope)):
                conflicting_projects = sorted(project_scope_set - set(common_scope))
                project_names = Project.objects.filter(
                    id__in=conflicting_projects, tenant_id=tenant_id, is_disable=False
                ).values_list("name", flat=True)
                subprocess.append(common_template.pipeline_template.name)
                conflict_details.update(project_names)

        if subprocess:
            error_messages = (
                f"当前流程与子流程 {', '.join(subprocess)} 的可见范围存在冲突，"
                f"请遵循父流程的可见范围不能超出子流程的规则，需要移除项目 {', '.join(set(conflict_details))}"
            )
            raise ValueError(error_messages)

    def import_operation_check(self, template_data, tenant_id=None):
        templates = template_data["template"]
        tenant_id = tenant_id if tenant_id is not None else get_current_tenant_id()
        existing = self.filter(pk__in=list(templates))
        # 覆盖导入也可以恢复软删除的记录，因此必须计入已删除流程。
        writable = existing.filter(self._scope(tenant_id, tenant_id == SYSTEM_TENANT_ID))
        data = super().import_operation_check(
            template_data,
            extra_filters={"id__in": writable.values("pk")},
            version_scope={"tenant_id": tenant_id, "tenant_mode": TENANT_MODE_SINGLE},
        )
        has_business_template = any(t.get("business_id") or t.get("project_id") for t in templates.values())
        has_other_tenant_template = existing.exclude(pk__in=writable.values("pk")).exists()
        # 旧格式的子流程 ID 指向导出文件里的 pipeline 模板。新建项默认私有，
        # 只有被覆盖的全租户子流程才能继续被全租户父流程引用。
        global_ids = set(writable.filter(tenant_mode=TENANT_MODE_GLOBAL).values_list("pk", flat=True))
        shared = {t["pipeline_template_str_id"] for pk, t in templates.items() if int(pk) in global_ids}
        pipelines = template_data["pipeline_template_data"]["template"]
        invalid_child = any(
            act.get("type") == "SubProcess" and act.get("template_id") not in shared
            for key in shared
            for act in pipelines[key]["tree"]["activities"].values()
        )
        has_proxy = any(_has_executor_proxy(pipelines[key]["tree"]) for key in shared)
        try:
            has_fixed_group = any(
                self.has_fixed_chat_group(t.get("notify_receivers") or {})
                for pk, t in templates.items()
                if int(pk) in global_ids
            )
        except ValueError:
            has_fixed_group = True
        if has_business_template or has_other_tenant_template or invalid_child or has_proxy or has_fixed_group:
            data["can_override"] = False
            data["override_template"] = []
        return data

    def export_templates(self, template_id_list, **kwargs):
        tenant_id = kwargs.setdefault("tenant_id", get_current_tenant_id())
        # 导出必须明确报告缺失的定义，避免生成不完整的全量备份。
        visible = self.filter(self._scope(tenant_id, include_global=True), is_deleted=False)
        qs = visible
        if not kwargs.get("is_full"):
            qs = qs.filter(id__in=template_id_list)
        template_id_list = list(qs.values_list("id", flat=True))

        restricted_templates = [
            str(t["id"]) for t in qs.values("id", "extra_info") if t.get("extra_info", {}).get("project_scope") != ["*"]
        ]

        if restricted_templates:
            raise FlowExportError(f"禁止导出设置了可见范围的公共流程: {', '.join(restricted_templates)}")
        data = super().export_templates(template_id_list, **kwargs)
        # 旧版本可能保存了越界引用，导出文件不能包含当前租户不可见的子流程。
        # 多版本子流程的导出键可能是临时 ID，可见性按原始流程定义校验。
        exported = {row.get("template_id", key) for key, row in data["pipeline_template_data"]["template"].items()}
        allowed = visible.filter(pipeline_template_id__in=exported).values_list("pipeline_template_id", flat=True)
        if exported.difference(allowed):
            raise FlowExportError(_("公共流程包含不可见的子流程"))
        return data

    def import_templates(self, template_data, override, operator=None, tenant_id=None, check_info=None):
        check_info = check_info or self.import_operation_check(template_data, tenant_id=tenant_id)

        for template in template_data["pipeline_template_data"]["template"].values():
            fill_default_version_to_service_activities(template["tree"])

        # operation validation check
        if override and (not check_info["can_override"]):
            message = _("流程导入失败, 不允许项目流程覆盖公共流程、跨租户覆盖或全租户流程引用私有子流程、配置执行代理人或固定通知群, 请检查后重试 | import_templates")
            logger.error(message)
            return {"result": False, "message": message, "data": 0, "code": err_code.INVALID_OPERATION.code}

        resolved_tenant_id = tenant_id if tenant_id is not None else get_current_tenant_id()

        def defaults_getter(template_dict):
            # 兼容升级前已经导出的 DAT 文件。
            template_dict = filter_shared_notifications(template_dict, resolved_tenant_id)
            return {
                "category": template_dict["category"],
                "notify_type": template_dict["notify_type"],
                "notify_receivers": template_dict["notify_receivers"],
                "time_out": template_dict["time_out"],
                "pipeline_template_id": template_dict["pipeline_template_id"],
                "is_deleted": False,
                "tenant_id": resolved_tenant_id,
            }

        return super(CommonTemplateManager, self)._perform_import(
            template_data=template_data,
            version_scope={"tenant_id": resolved_tenant_id, "tenant_mode": TENANT_MODE_SINGLE},
            check_info=check_info,
            override=override,
            defaults_getter=defaults_getter,
            operator=operator,
        )

    def check_template_project_scope(self, project_id, template):
        project_scope = template.extra_info.get("project_scope") or []
        if not ("*" in project_scope or project_id in project_scope):
            return {"result": False, "message": f"项目{project_id}不在公共流程{template.id}的使用范围内"}
        return {"result": True}


class CommonTemplate(BaseTemplate):
    """
    @summary: common templates maintained by admin, which all businesses could use to creating tasks
    """

    tenant_id = models.CharField(_("租户ID"), default="default", max_length=64, db_index=True)
    tenant_mode = models.CharField(
        _("租户模式"),
        max_length=16,
        default=TENANT_MODE_SINGLE,
        choices=TENANT_MODE_CHOICES,
        db_index=True,
        help_text=_("single: 单租户（仅本租户可见）; global: 全租户（所有租户可见）"),
    )
    extra_info = models.JSONField(_("额外信息"), default=get_default_project_scope)

    objects = CommonTemplateManager()

    @property
    def owner_tenant_id(self):
        return SYSTEM_TENANT_ID if self.tenant_mode == TENANT_MODE_GLOBAL else self.tenant_id

    def owned_by_tenant(self, tenant_id):
        return tenant_id == self.owner_tenant_id

    def owner_for(self, tenant_id):
        return self.creator if tenant_id and self.owned_by_tenant(tenant_id) else ""

    def bind_business(self, pipeline_tree, project, *, supplied=()):
        """仅为全租户流程绑定执行项目，不改变私有流程原有的业务配置。"""
        if self.tenant_mode == TENANT_MODE_GLOBAL:
            from gcloud.template_base.utils import bind_shared_business

            # 历史版本、已保存的子流程也要检查，不静默切换执行身份。
            if _has_executor_proxy(pipeline_tree):
                raise PipelineException(_("全租户流程不能使用节点执行代理人，请移除代理人后重试"))
            bind_shared_business(pipeline_tree, project.bk_biz_id, supplied=supplied)

    class Meta(BaseTemplate.Meta):
        verbose_name = _("公共流程模板 CommonTemplate")
        verbose_name_plural = _("公共流程模板 CommonTemplate")
        indexes = [
            models.Index(fields=["tenant_mode", "tenant_id", "is_deleted"], name="idx_common_tpl_tenant"),
        ]
