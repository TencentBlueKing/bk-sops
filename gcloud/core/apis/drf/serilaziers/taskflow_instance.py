# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community
Edition) available.
Copyright (C) 2017-2022 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at
http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
import typing
from copy import deepcopy

from django.utils import timezone
from pipeline.core.constants import PE
from pipeline.exceptions import PipelineException
from rest_framework import serializers

from gcloud.common_template.models import CommonTemplate
from gcloud.constants import DATETIME_FORMAT, TASK_CREATE_METHOD, TASK_FLOW_TYPE, TEMPLATE_SOURCE, TaskCreateMethod
from gcloud.contrib.appmaker.models import AppMaker
from gcloud.core.apis.drf.serilaziers import ProjectSerializer
from gcloud.core.apis.drf.serilaziers.taskflow import TaskSerializer
from gcloud.core.models import Project
from gcloud.taskflow3.models import TaskFlowInstance
from gcloud.taskflow3.utils import validate_executor_proxy
from gcloud.tasktmpl3.models import TaskTemplate
from pipeline_web.parser.validator import validate_web_pipeline_tree
from pipeline_web.preview_base import PipelineTemplateWebPreviewer


class TaskFlowInstanceSerializer(TaskSerializer):
    id = serializers.IntegerField(help_text="任务ID")
    instance_id = serializers.IntegerField(help_text="任务实例ID")
    category_name = serializers.CharField(help_text="分类名称")
    creator_name = serializers.CharField(help_text="创建者名称")
    executor_name = serializers.CharField(help_text="执行者名称")
    elapsed_time = serializers.IntegerField(help_text="执行耗时")

    class Meta:
        model = TaskFlowInstance
        fields = "__all__"


class TaskFlowInstanceListSerializer(serializers.ModelSerializer):
    project = ProjectSerializer()
    create_time = serializers.DateTimeField(
        format="%Y-%m-%d %H:%M:%S %z", read_only=True, source="pipeline_instance.create_time"
    )
    finish_time = serializers.DateTimeField(
        format="%Y-%m-%d %H:%M:%S %z", read_only=True, source="pipeline_instance.finish_time"
    )
    start_time = serializers.DateTimeField(
        format="%Y-%m-%d %H:%M:%S %z", read_only=True, source="pipeline_instance.start_time"
    )
    name = serializers.CharField(source="pipeline_instance.name", read_only=True)
    is_expired = serializers.BooleanField(source="pipeline_instance.is_expired", read_only=True)
    is_finished = serializers.BooleanField(source="pipeline_instance.is_finished", read_only=True)
    is_revoked = serializers.BooleanField(source="pipeline_instance.is_revoked", read_only=True)
    is_started = serializers.BooleanField(source="pipeline_instance.is_started", read_only=True)
    executor_name = serializers.CharField(help_text="执行者名称", read_only=True)

    class Meta:
        model = TaskFlowInstance
        fields = [
            "id",
            "name",
            "create_method",
            "finish_time",
            "creator_name",
            "executor_name",
            "is_deleted",
            "is_expired",
            "is_finished",
            "is_revoked",
            "is_started",
            "template_id",
            "template_source",
            "create_time",
            "start_time",
            "project",
            "current_flow",
            "engine_ver",
            "flow_type",
            "recorded_executor_proxy",
        ]


class RetrieveTaskFlowInstanceSerializer(TaskFlowInstanceSerializer):
    pipeline_tree = serializers.SerializerMethodField()
    template_name = serializers.SerializerMethodField()
    primitive_template_id = serializers.SerializerMethodField()
    primitive_template_source = serializers.SerializerMethodField()
    constants_info = serializers.SerializerMethodField()

    def get_pipeline_tree(self, obj):
        return json.dumps(obj.pipeline_tree)

    def get_template_name(self, obj):
        try:
            return obj.template.pipeline_template.name
        except Exception:
            return None

    def get_primitive_template_id(self, obj):
        primitive_template_id = obj.template_id
        if getattr(obj, "is_child_taskflow", False) and getattr(obj, "extra_info", None):
            extra_info = json.loads(obj.extra_info)
            primitive_template_id = extra_info.get("primitive_template_id")
            if primitive_template_id:
                return str(primitive_template_id)
        return primitive_template_id

    def get_primitive_template_source(self, obj):
        primitive_template_source = obj.template_source
        if getattr(obj, "is_child_taskflow", False) and getattr(obj, "extra_info", None):
            extra_info = json.loads(obj.extra_info)
            primitive_template_source = extra_info.get("primitive_template_source")
            if primitive_template_source:
                return primitive_template_source
        return primitive_template_source

    def get_constants_info(self, obj) -> typing.Dict[str, typing.Any]:
        """获取创建任务传入的全局变量信息"""

        # has_key - 是否通过预期方式（目前指 API 调用）的方式，传入全局变量参数
        # keys_in_constants_parameter - 传入的全局变量参数键名
        # has_key = True 时，页面重试填参时仅允许编辑 keys_in_constants_parameter 中的参数，并且不做强制校验
        constants_info: typing.Dict[str, typing.Any] = {"has_key": False, "keys_in_constants_parameter": []}

        if not (
            getattr(obj, "create_method", TaskCreateMethod.APP.value) == TaskCreateMethod.API.value
            and getattr(obj, "extra_info", None)
        ):
            return constants_info

        extra_info: typing.Dict = json.loads(obj.extra_info)

        # 对于存量没有记录传入参数键名的任务，保持原来的重试填参逻辑
        if "keys_in_constants_parameter" not in extra_info:
            return constants_info

        constants_info["has_key"] = True
        constants_info["keys_in_constants_parameter"] = extra_info["keys_in_constants_parameter"]
        return constants_info


class CreateTaskFlowInstanceSerializer(TaskSerializer):
    id = serializers.IntegerField(help_text="任务ID", read_only=True)
    instance_id = serializers.IntegerField(help_text="任务实例ID", read_only=True)
    name = serializers.CharField(help_text="任务名称")
    description = serializers.CharField(help_text="任务描述", allow_blank=True, write_only=True)
    project = serializers.IntegerField(help_text="项目ID", write_only=True)
    template = serializers.IntegerField(help_text="模板ID", write_only=True)
    creator = serializers.CharField(help_text="创建人")
    pipeline_tree = serializers.CharField(help_text="pipeline流程树")
    create_method = serializers.ChoiceField(choices=TASK_CREATE_METHOD, help_text="创建方式")
    create_info = serializers.IntegerField(help_text="创建信息,使用轻应用创建任务时传入轻应用ID", default=-1)
    flow_type = serializers.ChoiceField(choices=TASK_FLOW_TYPE, help_text="任务类型")
    template_source = serializers.ChoiceField(choices=TEMPLATE_SOURCE, help_text="模板来源")

    def validate_project(self, value):
        tenant_id = getattr(getattr(self.context.get("request"), "user", None), "tenant_id", "")
        try:
            project = Project.objects.get(id=int(value), tenant_id=tenant_id, is_disable=False)
        except Project.DoesNotExist:
            raise serializers.ValidationError(f"id={value}的项目不存在")
        return project

    def validate_template(self, value):
        template_source = self.initial_data.get("template_source")
        if template_source not in ("project", "common"):
            raise serializers.ValidationError("不支持的模板来源")
        model_cls = TaskTemplate if template_source == "project" else CommonTemplate
        tenant_id = getattr(getattr(self.context.get("request"), "user", None), "tenant_id", "")
        filters = {"id": value, "is_deleted": False}
        if template_source == "project":
            filters["project__tenant_id"] = tenant_id
            project_id = self.initial_data.get("project")
            if project_id is not None:
                try:
                    filters["project_id"] = int(project_id)
                except (TypeError, ValueError):
                    raise serializers.ValidationError(f"id={project_id}的项目不存在")
        else:
            filters["tenant_id"] = tenant_id
        try:
            template = model_cls.objects.get(**filters)
        except model_cls.DoesNotExist:
            raise serializers.ValidationError(f"id={value}的模板不存在")
        if not getattr(template, "pipeline_template_id", None):
            raise serializers.ValidationError(f"id={value}的模板数据异常")
        self._validated_template = template
        return template

    def validate_create_method(self, value):
        if value == "app_maker":
            app_maker_id = self.initial_data["create_info"]
            tenant_id = getattr(getattr(self.context.get("request"), "user", None), "tenant_id", "")
            try:
                self._app_maker = AppMaker.objects.get(id=app_maker_id, project__tenant_id=tenant_id, is_deleted=False)
            except AppMaker.DoesNotExist:
                raise serializers.ValidationError(f"id={app_maker_id}的轻应用不存在")
        return value

    def validate_pipeline_tree(self, value):
        try:
            value = json.loads(value)
        except (TypeError, ValueError) as e:
            raise serializers.ValidationError(f"pipeline_tree格式不正确: {e}")
        if not isinstance(value, dict) or not isinstance(value.get(PE.activities), dict) or not value[PE.activities]:
            raise serializers.ValidationError("流程树缺少有效任务节点")
        try:
            validate_web_pipeline_tree(value)
        except PipelineException as e:
            raise serializers.ValidationError(str(e))
        return value

    @staticmethod
    def _build_pipeline_tree_from_template(template, submitted_tree, username):
        if not template or not getattr(template, "pipeline_template_id", None):
            raise serializers.ValidationError("关联模板数据异常")

        try:
            origin_template_tree = template.get_pipeline_tree_by_version()
        except Exception as e:
            raise serializers.ValidationError(f"获取模板流程树失败: {e}")

        if (
            not isinstance(origin_template_tree, dict)
            or not isinstance(origin_template_tree.get(PE.activities), dict)
            or not origin_template_tree[PE.activities]
        ):
            raise serializers.ValidationError("模板流程树缺少有效任务节点")

        if (
            not isinstance(submitted_tree, dict)
            or not isinstance(submitted_tree.get(PE.activities), dict)
            or not submitted_tree[PE.activities]
        ):
            raise serializers.ValidationError("流程树缺少有效任务节点")

        try:
            validate_executor_proxy(submitted_tree, username, template_pipeline_tree=origin_template_tree)
        except PipelineException as e:
            raise serializers.ValidationError(str(e))

        template_tree = deepcopy(origin_template_tree)
        template_activities = template_tree[PE.activities]
        submitted_activities = submitted_tree[PE.activities]

        extra_activity_ids = [act_id for act_id in submitted_activities if act_id not in template_activities]
        if extra_activity_ids:
            raise serializers.ValidationError(f"流程树包含不属于模板的节点: {', '.join(extra_activity_ids)}")

        exclude_task_nodes_id = []
        for act_id, act in template_activities.items():
            if act_id not in submitted_activities:
                if not act.get("optional"):
                    raise serializers.ValidationError(f"非可选节点[{act_id}]不可跳过")
                exclude_task_nodes_id.append(act_id)

        try:
            PipelineTemplateWebPreviewer.preview_pipeline_tree_exclude_task_nodes(template_tree, exclude_task_nodes_id)
        except Exception as e:
            raise serializers.ValidationError(f"根据模板构建任务流程树失败: {e}")

        if not template_tree.get(PE.activities):
            raise serializers.ValidationError("任务流程树缺少有效任务节点")

        submitted_constants = submitted_tree.get(PE.constants)
        if not isinstance(submitted_constants, dict):
            submitted_constants = {}

        for key, constant in template_tree.get(PE.constants, {}).items():
            if constant.get("is_meta") and "meta" not in constant:
                constant["meta"] = deepcopy(constant)
                if isinstance(constant.get("value"), dict):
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
                constant["value"] = deepcopy(submitted_const["value"])

        try:
            validate_web_pipeline_tree(template_tree)
            validate_executor_proxy(template_tree, username, template_pipeline_tree=origin_template_tree)
        except PipelineException as e:
            raise serializers.ValidationError(str(e))

        return template_tree

    def validate(self, attrs):
        template_source = attrs.get("template_source")
        template = attrs.get("template") or getattr(self, "_validated_template", None)
        project = attrs.get("project")
        if attrs.get("create_method") == TaskCreateMethod.APP_MAKER.value:
            app_maker = self._app_maker
            if (
                template_source != "project"
                or project.id != app_maker.project_id
                or template.id != app_maker.task_template_id
            ):
                raise serializers.ValidationError("轻应用关联的项目或流程不匹配")
        if template_source == "project":
            if getattr(template, "project_id", None) != project.id:
                raise serializers.ValidationError("模板与目标项目不匹配")
        elif template_source == "common":
            result = CommonTemplate.objects.check_template_project_scope(str(project.id), template)
            if not result["result"]:
                raise serializers.ValidationError(f"新建任务失败，{result['message']}")
        else:
            raise serializers.ValidationError("不支持的模板来源")

        username = getattr(getattr(self.context.get("request"), "user", None), "username", "") or attrs.get(
            "creator", ""
        )
        attrs["pipeline_tree"] = self._build_pipeline_tree_from_template(template, attrs.get("pipeline_tree"), username)
        return attrs

    class Meta:
        model = TaskFlowInstance
        exclude = ["current_flow"]


class ListChildrenTaskFlowQuerySerializer(serializers.Serializer):
    root_task_id = serializers.IntegerField(help_text="根任务ID")
    project_id = serializers.IntegerField(help_text="项目ID, 用于鉴权")


class ListChildrenTaskFlowResponseSerializer(serializers.Serializer):
    tasks = serializers.ListSerializer(child=TaskFlowInstanceSerializer())
    relations = serializers.DictField(help_text="任务关系, key为父任务ID, value为子任务ID列表")


class RootTaskflowQuerySerializer(serializers.Serializer):
    task_ids = serializers.CharField(help_text="任务ID列表, 多个任务ID之间用逗号分隔")
    project_id = serializers.IntegerField(help_text="项目ID, 用于鉴权")


class NodeSnapshotQuerySerializer(serializers.Serializer):
    node_id = serializers.CharField(help_text="节点ID", required=True)
    subprocess_stack = serializers.CharField(help_text="子流程节点堆栈信息", required=True)

    def to_representation(self, instance):
        data = super(NodeSnapshotQuerySerializer, self).to_representation(instance)
        data["subprocess_stack"] = json.loads(data.get("subprocess_stack", "[]"))
        return data


class NodeSnapshotResponseSerializer(serializers.Serializer):
    component = serializers.DictField(help_text="组件快照信息")


class RootTaskflowResponseSerializer(serializers.Serializer):
    has_children_taskflow = serializers.DictField(help_text="是否有子任务流, key为任务ID, value为是否有子任务")


class NodeExecutionRecordQuerySerializer(serializers.Serializer):
    template_node_id = serializers.CharField(help_text="查询节点对应的流程节点 ID")


class NodeExecutionTimeSerializer(serializers.Serializer):
    archived_time = serializers.DateTimeField(
        help_text="归档时间", default_timezone=timezone.get_current_timezone(), format=DATETIME_FORMAT
    )
    elapsed_time = serializers.IntegerField(help_text="执行耗时")


class NodeExecutionRecordResponseSerializer(serializers.Serializer):
    execution_time = serializers.ListField(child=NodeExecutionTimeSerializer(help_text="执行时间"))
    total = serializers.IntegerField(help_text="执行总数")
