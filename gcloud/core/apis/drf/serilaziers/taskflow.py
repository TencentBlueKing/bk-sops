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

from rest_framework import serializers

from gcloud.analysis_statistics.trace_context import CONTEXT_KEY, read_context, without_trace_context
from gcloud.core.apis.drf.serilaziers.project import ProjectSerializer
from gcloud.taskflow3.models import TaskFlowInstance


class TaskSerializer(serializers.ModelSerializer):
    def to_representation(self, instance):
        result = super().to_representation(instance)
        if "extra_info" in result:
            result["extra_info"] = without_trace_context(result["extra_info"])
        return result

    def validate_extra_info(self, value):
        value = without_trace_context(value)
        if self.instance:
            context = read_context(self.instance.extra_info)
            if context:
                try:
                    data = json.loads(value) if value else {}
                except ValueError:
                    raise serializers.ValidationError("Invalid task metadata")
                if not isinstance(data, dict):
                    raise serializers.ValidationError("Invalid task metadata")
                value = json.dumps({**data, CONTEXT_KEY: context})
        return value

    create_time = serializers.DateTimeField(
        format="%Y-%m-%d %H:%M:%S %z", read_only=True, source="pipeline_instance.create_time"
    )
    finish_time = serializers.DateTimeField(
        format="%Y-%m-%d %H:%M:%S %z", read_only=True, source="pipeline_instance.finish_time"
    )
    start_time = serializers.DateTimeField(
        format="%Y-%m-%d %H:%M:%S %z", read_only=True, source="pipeline_instance.start_time"
    )
    is_expired = serializers.BooleanField(source="pipeline_instance.is_expired", read_only=True)
    is_finished = serializers.BooleanField(source="pipeline_instance.is_finished", read_only=True)
    is_revoked = serializers.BooleanField(source="pipeline_instance.is_revoked", read_only=True)
    is_started = serializers.BooleanField(source="pipeline_instance.is_started", read_only=True)
    executor_name = serializers.CharField(help_text="执行者名称", read_only=True)
    name = serializers.CharField(source="pipeline_instance.name", read_only=True)
    subprocess_info = serializers.JSONField(read_only=True)
    pipeline_tree = serializers.CharField(read_only=True)
    project = ProjectSerializer()

    class Meta:
        model = TaskFlowInstance
        fields = "__all__"


class TaskSimpleSerializer(serializers.ModelSerializer):
    """
    任务实例的简单返回，默认只返回一部分职能化任务用到的字段
    """

    id = serializers.IntegerField()
    is_expired = serializers.BooleanField(source="pipeline_instance.is_expired", read_only=True)
    is_finished = serializers.BooleanField(source="pipeline_instance.is_finished", read_only=True)
    is_revoked = serializers.BooleanField(source="pipeline_instance.is_revoked", read_only=True)
    is_started = serializers.BooleanField(source="pipeline_instance.is_started", read_only=True)
    name = serializers.CharField(source="pipeline_instance.name", read_only=True)
    project = ProjectSerializer()

    class Meta:
        model = TaskFlowInstance
        fields = ["id", "is_expired", "is_finished", "is_revoked", "is_started", "name", "project"]
