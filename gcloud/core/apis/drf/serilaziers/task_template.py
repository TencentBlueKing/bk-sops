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
from collections.abc import Mapping

from django.db import connection
from django.utils.translation import gettext_lazy as _
from pipeline.exceptions import PipelineException
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from gcloud.common_template.models import CommonTemplate
from gcloud.constants import DATETIME_FORMAT, TASK_CATEGORY
from gcloud.core.apis.drf.serilaziers.project import ProjectSerializer
from gcloud.core.apis.drf.serilaziers.template import BaseTemplateSerializer
from gcloud.core.models import Project
from gcloud.taskflow3.utils import validate_executor_proxy
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.utils.validate import OutboundCallbackValidator


def _create_project_id(params):
    if not isinstance(params, Mapping) or "project" not in params:
        raise serializers.ValidationError({"project": [_("请提供项目 ID")]})
    if hasattr(params, "getlist") and len(params.getlist("project")) != 1:
        raise serializers.ValidationError({"project": [_("项目参数不能重复")]})

    # 与原序列化器使用相同的整数解析规则，按项目主键类型限制取值范围。
    max_id = connection.ops.integer_field_ranges[Project._meta.pk.get_internal_type()][1]
    try:
        return serializers.IntegerField(min_value=1, max_value=max_id).run_validation(params["project"])
    except serializers.ValidationError as exc:
        raise serializers.ValidationError({"project": exc.detail}) from exc


def resolve_template_create_project_id(request):
    project_id = _create_project_id(request.data)
    if "project" in request.query_params and _create_project_id(request.query_params) != project_id:
        raise serializers.ValidationError({"project": [_("请求中的项目参数不一致")]})
    return project_id


class BaseTaskTemplateSerializer(BaseTemplateSerializer):
    project = ProjectSerializer()


class TaskTemplateListSerializer(BaseTaskTemplateSerializer):
    name = serializers.CharField(read_only=True, help_text="模板名称")
    category_name = serializers.CharField(read_only=True, help_text="分类名称")
    creator_name = serializers.CharField(read_only=True, help_text="创建者名称")
    editor_name = serializers.CharField(read_only=True, help_text="编辑者名称")
    create_time = serializers.DateTimeField(help_text="创建时间", format=DATETIME_FORMAT)
    edit_time = serializers.DateTimeField(help_text="编辑时间", format=DATETIME_FORMAT)
    template_id = serializers.CharField(read_only=True, help_text="模板id")
    version = serializers.CharField(read_only=True, help_text="版本")
    subprocess_info = serializers.DictField(read_only=True, help_text="子流程信息")
    subprocess_has_update = serializers.BooleanField(read_only=True, help_text="子流程是否更新")
    has_subprocess = serializers.BooleanField(read_only=True, help_text="是否有子流程")
    description = serializers.CharField(read_only=True, help_text="流程描述", source="pipeline_template.description")

    class Meta:
        model = TaskTemplate
        fields = "__all__"


class TaskTemplateSerializer(TaskTemplateListSerializer):
    pipeline_tree = serializers.SerializerMethodField(read_only=True, help_text="pipeline_tree")

    def get_pipeline_tree(self, obj):
        return json.dumps(obj.pipeline_tree)


class TopCollectionTaskTemplateSerializer(TaskTemplateSerializer):
    is_collected = serializers.BooleanField(read_only=True, help_text="是否收藏")
    collection_id = serializers.IntegerField(read_only=True, help_text="收藏ID")


class CreateTaskTemplateSerializer(BaseTaskTemplateSerializer):

    name = serializers.CharField(help_text="流程模板名称")
    category = serializers.ChoiceField(choices=TASK_CATEGORY, help_text="模板分类")
    time_out = serializers.IntegerField(help_text="超时时间", required=False)
    description = serializers.CharField(help_text="流程模板描述", allow_blank=True, required=False)
    executor_proxy = serializers.CharField(help_text="执行代理", allow_blank=True, required=False)
    template_labels = serializers.ListField(help_text="模板label", required=False)
    default_flow_type = serializers.CharField(help_text="默认流程类型")
    pipeline_tree = serializers.CharField()
    project = serializers.IntegerField(write_only=True)
    template_id = serializers.CharField(help_text="模板ID", source="id", read_only=True)
    webhook_configs = serializers.JSONField(help_text="webhook配置", required=False)
    enable_webhook = serializers.BooleanField(help_text="是否启用webhook", required=False)

    def validate_project(self, value):
        tenant_id = getattr(getattr(self.context.get("request"), "user", None), "tenant_id", "")
        try:
            return Project.objects.get(id=value, tenant_id=tenant_id, is_disable=False)
        except Project.DoesNotExist:
            raise serializers.ValidationError(_("project不存在"))

    def validate_executor_proxy(self, value):
        user = getattr(self.context.get("request"), "user", None)
        if not user:
            raise serializers.ValidationError("user can not be empty.")
        if user.username != value and value:
            raise serializers.ValidationError(_("代理人仅可设置为本人"))
        return value

    def validate(self, attrs):
        pipeline_tree = json.loads(attrs["pipeline_tree"])
        self._validate_ai_notify_group(attrs.get("ai_notify_group"))
        project_id = attrs["project"].id
        if self.instance and project_id != self.instance.project_id:
            raise serializers.ValidationError(_("流程所属项目与请求项目不一致，不允许更新"))

        user = getattr(self.context.get("request"), "user", None)
        username = getattr(user, "username", "")
        old_pipeline_tree = (
            self.instance.pipeline_tree
            if self.instance is not None and getattr(self.instance, "pipeline_template_id", None)
            else None
        )
        try:
            validate_executor_proxy(pipeline_tree, username, template_pipeline_tree=old_pipeline_tree)
        except PipelineException as e:
            raise serializers.ValidationError(str(e))

        try:
            CommonTemplate.objects.validate_subprocess_scope(
                pipeline_tree, attrs["project"].tenant_id, None, project=attrs["project"]
            )
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc
        return attrs

    @staticmethod
    def _validate_ai_notify_group(ai_notify_group):
        if not isinstance(ai_notify_group, dict):
            return
        for group_config in ai_notify_group.values():
            if not isinstance(group_config, dict):
                continue
            webhook = group_config.get("web_hook")
            if not webhook:
                continue
            valid_url, _allowed_domains = OutboundCallbackValidator.validate_ai_notify_webhook(webhook)
            if not valid_url:
                raise serializers.ValidationError("AI notify webhook host is not allowed")

    class Meta:
        model = TaskTemplate
        fields = [
            "name",
            "category",
            "time_out",
            "description",
            "executor_proxy",
            "template_labels",
            "default_flow_type",
            "notify_type",
            "notify_receivers",
            "ai_notify_type",
            "ai_notify_group",
            "pipeline_tree",
            "project",
            "template_id",
            "webhook_configs",
            "enable_webhook",
        ]


class AuthorizedTaskTemplateCreateSerializer(CreateTaskTemplateSerializer):
    """仅供项目流程创建使用，更新和审计沿用原序列化器。"""

    def validate_project(self, value):
        project = self.context.get("authorized_project")
        if project is None or project.pk != value or project.tenant_id != self.context["request"].user.tenant_id:
            raise PermissionDenied
        return project


class ProjectInfoQuerySerializer(serializers.Serializer):
    project_id = serializers.IntegerField(help_text="项目ID")


class ProjectFilterQuerySerializer(serializers.Serializer):
    project__id = serializers.IntegerField(help_text="项目ID")


class TemplateLabelQuerySerializer(serializers.Serializer):
    label_ids = serializers.ListField(
        child=serializers.IntegerField(), allow_empty=True, required=True, help_text="标签ID列表"
    )


class WebhookConfigQuerySerializer(serializers.Serializer):
    project_id = serializers.IntegerField(help_text=_("project id"), required=True)
    method = serializers.CharField(help_text=_("webhook method"), max_length=255, required=True)
    endpoint = serializers.URLField(help_text=_("webhook endpoint"), max_length=255, required=True)
    headers = serializers.JSONField(help_text=_("webhook headers"), required=False)
    authorization = serializers.JSONField(help_text=_("webhook authorization"), required=False)
