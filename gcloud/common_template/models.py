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

from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from gcloud import err_code
from gcloud.constants import SYSTEM_TENANT_ID, TENANT_MODE_CHOICES, TENANT_MODE_GLOBAL, TENANT_MODE_SINGLE
from gcloud.core.utils.sites.open.tenant_tools import get_current_tenant_id
from gcloud.exceptions import FlowExportError
from gcloud.template_base.models import BaseTemplate, BaseTemplateManager
from gcloud.template_base.utils import fill_default_version_to_service_activities

logger = logging.getLogger("root")


def get_default_project_scope():
    """获取默认的项目范围配置"""
    return {"project_scope": ["*"]}


class CommonTemplateManager(BaseTemplateManager):
    def tenant_filter(self, tenant_id, include_global=True):
        """
        多租户过滤查询集

        仅返回「租户可见且未删除」的流程，内部已强制过滤 is_deleted=False，调用方无需重复添加。

        :param tenant_id: 租户ID
        :param include_global: 是否包含全租户模式的流程（默认 True）
        :return: 过滤后的查询集

        使用示例:
            # 获取租户可见的所有流程（包括 global）
            CommonTemplate.objects.tenant_filter(tenant_id)

            # 只获取租户自己的流程（不包括 global）
            CommonTemplate.objects.tenant_filter(tenant_id, include_global=False)
        """
        if include_global:
            return self.filter(Q(tenant_mode=TENANT_MODE_GLOBAL) | Q(tenant_id=tenant_id), is_deleted=False)
        else:
            return self.filter(tenant_id=tenant_id, is_deleted=False)

    def tenant_get(self, tenant_id, include_global=True, **kwargs):
        """
        多租户获取单个对象

        :param tenant_id: 租户ID
        :param include_global: 是否包含全租户模式的流程（默认 True）
        :param kwargs: 其他过滤条件
        :return: 单个模板对象
        :raises: CommonTemplate.DoesNotExist

        使用示例:
            # 获取指定 ID 的流程（租户可见）
            template = CommonTemplate.objects.tenant_get(tenant_id, id=123, is_deleted=False)
        """
        queryset = self.tenant_filter(tenant_id, include_global)
        return queryset.get(**kwargs)

    def writable_by(self, tenant_id):
        """私有流程只允许所属租户写入，全局流程仅允许 system 租户写入。"""
        scope = Q(tenant_mode=TENANT_MODE_SINGLE, tenant_id=tenant_id)
        if tenant_id == SYSTEM_TENANT_ID:
            scope |= Q(tenant_mode=TENANT_MODE_GLOBAL)
        return self.filter(scope, is_deleted=False)

    def import_operation_check(self, template_data, tenant_id=None):
        extra_filters = {"tenant_id": tenant_id} if tenant_id is not None else None
        data = super(CommonTemplateManager, self).import_operation_check(template_data, extra_filters=extra_filters)

        # business template cannot override common template
        has_business_template = any(
            [tmpl.get("business_id") or tmpl.get("project_id") for _, tmpl in list(template_data["template"].items())]
        )
        has_other_tenant_template = False
        if tenant_id is not None:
            has_other_tenant_template = (
                self.filter(pk__in=list(template_data["template"].keys())).exclude(tenant_id=tenant_id).exists()
            )
        if has_business_template or has_other_tenant_template:
            data["can_override"] = False
            data["override_template"] = []
        return data

    def export_templates(self, template_id_list, **kwargs):
        tenant_id = kwargs.get("tenant_id")
        query_filters = {"is_deleted": False}
        if tenant_id is not None:
            query_filters["tenant_id"] = tenant_id
        if kwargs.get("is_full"):
            template_id_list = list(self.filter(**query_filters).values_list("id", flat=True))
        elif tenant_id is not None:
            template_id_list = list(self.filter(id__in=template_id_list, **query_filters).values_list("id", flat=True))

        restricted_templates = [
            str(t["id"])
            for t in self.filter(id__in=template_id_list, **query_filters).values("id", "extra_info")
            if t.get("extra_info", {}).get("project_scope") != ["*"]
        ]

        if restricted_templates:
            raise FlowExportError(f"禁止导出设置了可见范围的公共流程: {', '.join(restricted_templates)}")
        return super().export_templates(template_id_list, **kwargs)

    def import_templates(self, template_data, override, operator=None, tenant_id=None):
        check_info = self.import_operation_check(template_data, tenant_id=tenant_id)

        for template in template_data["pipeline_template_data"]["template"].values():
            fill_default_version_to_service_activities(template["tree"])

        # operation validation check
        if override and (not check_info["can_override"]):
            message = _("流程导入失败, 不能使用项目流程覆盖公共流程或跨租户覆盖模板, 请检查后重试 | import_templates")
            logger.error(message)
            return {"result": False, "message": message, "data": 0, "code": err_code.INVALID_OPERATION.code}

        resolved_tenant_id = tenant_id if tenant_id is not None else get_current_tenant_id()

        def defaults_getter(template_dict):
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
            check_info=check_info,
            override=override,
            defaults_getter=defaults_getter,
            operator=operator,
        )

    def check_template_project_scope(self, project_id, template):
        if not isinstance(template, CommonTemplate):
            template = self.get(id=template)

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

    class Meta(BaseTemplate.Meta):
        verbose_name = _("公共流程模板 CommonTemplate")
        verbose_name_plural = _("公共流程模板 CommonTemplate")
        indexes = [
            models.Index(fields=["tenant_mode", "tenant_id", "is_deleted"], name="idx_common_tpl_tenant"),
        ]
