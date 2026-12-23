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
from typing import List

from django.db import IntegrityError, transaction
from django.utils.translation import gettext_lazy as _
from pipeline.models import TemplateScheme
from rest_framework import serializers

from gcloud.template_base.models import DefaultTemplateScheme
from gcloud.utils.drf.serializer import ReadWriteSerializerMethodField


class SchemesSerizlializer(serializers.Serializer):
    id = serializers.IntegerField(help_text="执行方案ID", required=False)
    data = serializers.CharField(help_text="执行方案数据")
    name = serializers.CharField(max_length=64, help_text="执行方案名称")


class TemplateSchemeSerializer(SchemesSerizlializer):
    id = serializers.IntegerField(read_only=True, help_text="执行方案ID")

    @staticmethod
    def scheme_key(pipeline_template_id, name, instance=None):
        # 项目流程和公共流程的业务 ID 可能相同。使用共享的流程定义主键，并与原数字前缀区分。
        # 未改名时保留已对外发布的方案 ID，包括旧格式和 DAT 导入生成的 ID。
        if instance is not None and instance.name == name:
            return instance.unique_id
        return f"p{pipeline_template_id}-{name}"

    @staticmethod
    def check_name(pipeline_template_id, name, exclude_id=None):
        # 旧方案与新方案的唯一键格式不同，仍须按所属流程检查重名。
        if TemplateScheme.objects.filter(template_id=pipeline_template_id, name=name).exclude(pk=exclude_id).exists():
            raise serializers.ValidationError(_("当前流程已有同名执行方案"))

    def create(self, validated_data):
        template_id = validated_data["template_id"]
        name = validated_data["name"]
        self.check_name(template_id, name)
        try:
            with transaction.atomic():
                return TemplateScheme.objects.create(unique_id=self.scheme_key(template_id, name), **validated_data)
        except IntegrityError:
            # 并发创建时由唯一键兜底，仅将同一流程的重名冲突转换为校验错误。
            self.check_name(template_id, name)
            raise

    def update(self, instance, validated_data):
        instance.data = validated_data["data"]
        instance.name = validated_data["name"]
        instance.save()
        return instance


class ParamsSerializer(serializers.Serializer):
    """
    查询及批量创建序列化使用
    """

    project_id = serializers.IntegerField(help_text="项目ID", required=False)
    template_id = serializers.IntegerField(help_text="流程ID")
    schemes = serializers.ListField(required=False, child=SchemesSerizlializer(), help_text="执行方案列表")


class DefaultTemplateSchemeSerializer(serializers.ModelSerializer):
    scheme_ids = ReadWriteSerializerMethodField(help_text="默认执行方案ID列表")

    def get_scheme_ids(self, obj) -> List[int]:
        if not getattr(obj, "default_scheme_ids") or not obj.default_scheme_ids:
            return []
        return [int(scheme_id) for scheme_id in obj.default_scheme_ids.split(",")]

    def set_scheme_ids(self, data):
        ids = serializers.ListField(child=serializers.IntegerField(min_value=1)).run_validation(data)
        return {"default_scheme_ids": ",".join(map(str, ids))}

    class Meta:
        model = DefaultTemplateScheme
        fields = ("id", "project_id", "template_id", "scheme_ids")
