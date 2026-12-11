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
        template_source = self.initial_data["template_source"]
        model_cls = TaskTemplate if template_source == "project" else CommonTemplate
        tenant_id = getattr(getattr(self.context.get("request"), "user", None), "tenant_id", "")
        filters = {"id": value, "is_deleted": False}
        filters["project__tenant_id" if template_source == "project" else "tenant_id"] = tenant_id
        try:
            template = model_cls.objects.get(**filters)
        except model_cls.DoesNotExist:
            raise serializers.ValidationError(f"id={value}的模板不存在")
        # 供 validate_pipeline_tree 以模板为基准重建执行树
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
            submitted_tree = json.loads(value)
            validate_web_pipeline_tree(submitted_tree)
        except PipelineException as e:
            raise serializers.ValidationError(str(e))
        pipeline_tree = self._rebuild_pipeline_tree_from_template(submitted_tree)
        self._validate_executor_proxy(pipeline_tree)
        return pipeline_tree

    def _rebuild_pipeline_tree_from_template(self, submitted_tree):
        """以模板树为基准重建任务执行树，客户端提交的树只用于取常量值与勾选的节点。

        直接落库客户端树会让调用方保留模板绑定关系、却把结构与插件换成任意内容执行
        （SOPS-07），因此节点、连线、插件及其参数一律取自服务端模板。
        """
        template = getattr(self, "_validated_template", None)
        if template is None:
            raise serializers.ValidationError("流程模板不存在，无法创建任务")
        if not getattr(template, "pipeline_template_id", None):
            raise serializers.ValidationError("流程模板没有可用的执行树")

        template_tree = deepcopy(template.get_pipeline_tree_by_version())
        if not isinstance(template_tree, dict) or not template_tree.get(PE.activities):
            raise serializers.ValidationError("流程模板没有可用的执行树")
        template_activity_ids = set(template_tree[PE.activities])
        submitted_activity_ids = set(submitted_tree.get(PE.activities) or {})
        unexpected_ids = submitted_activity_ids - template_activity_ids
        if unexpected_ids:
            raise serializers.ValidationError(f"任务流程树包含模板中不存在的节点: {','.join(sorted(unexpected_ids))}")

        exclude_task_nodes_id = []
        for activity_id in template_activity_ids - submitted_activity_ids:
            if not template_tree[PE.activities][activity_id].get("optional"):
                raise serializers.ValidationError(f"任务流程树缺少模板中的非可选节点: {activity_id}")
            exclude_task_nodes_id.append(activity_id)

        try:
            PipelineTemplateWebPreviewer.preview_pipeline_tree_exclude_task_nodes(template_tree, exclude_task_nodes_id)
        except Exception as e:
            # 预览器对不合法树只抛裸 Exception，这里统一转成参数错误而不是 500
            raise serializers.ValidationError(f"任务流程树不合法: {e}")

        self._apply_submitted_constant_values(template_tree, submitted_tree)
        return template_tree

    @staticmethod
    def _apply_submitted_constant_values(template_tree, submitted_tree):
        submitted_constants = submitted_tree.get(PE.constants) or {}
        for key, constant in template_tree[PE.constants].items():
            submitted_constant = submitted_constants.get(key)
            if isinstance(submitted_constant, dict) and "value" in submitted_constant:
                constant["value"] = submitted_constant["value"]

    def _validate_executor_proxy(self, pipeline_tree):
        """节点执行代理人只能是空、当前用户或流程模板中已保存的原值。"""
        request = self.context.get("request")
        username = getattr(getattr(request, "user", None), "username", "")
        template_source = self.initial_data.get("template_source")
        model_cls = TaskTemplate if template_source == "project" else CommonTemplate
        tenant_id = getattr(getattr(request, "user", None), "tenant_id", "")
        filters = {"id": self.initial_data.get("template"), "is_deleted": False}
        filters["project__tenant_id" if template_source == "project" else "tenant_id"] = tenant_id
        try:
            template_pipeline_tree = model_cls.objects.get(**filters).pipeline_tree
        except model_cls.DoesNotExist:
            template_pipeline_tree = None
        try:
            validate_executor_proxy(pipeline_tree, username, template_pipeline_tree)
        except ValueError as e:
            raise serializers.ValidationError(str(e))

    def validate(self, attrs):
        template_source = attrs.get("template_source")
        if attrs.get("create_method") == TaskCreateMethod.APP_MAKER.value:
            app_maker = self._app_maker
            if (
                template_source != "project"
                or attrs.get("project").id != app_maker.project_id
                or attrs.get("template").id != app_maker.task_template_id
            ):
                raise serializers.ValidationError("轻应用关联的项目或流程不匹配")
        if template_source == "common":
            template = attrs.get("template")
            project_id = attrs.get("project").id
            result = CommonTemplate.objects.check_template_project_scope(str(project_id), template)
            if not result["result"]:
                raise serializers.ValidationError(f"新建任务失败，{result['message']}")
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
