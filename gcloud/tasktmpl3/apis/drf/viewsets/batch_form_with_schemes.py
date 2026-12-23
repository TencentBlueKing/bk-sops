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

import itertools
import logging

from django.utils.translation import gettext_lazy as _
from drf_yasg.utils import swagger_auto_schema
from pipeline.models import TemplateScheme
from rest_framework import permissions
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from gcloud.common_template.models import CommonTemplate
from gcloud.constants import COMMON, PROJECT
from gcloud.tasktmpl3.apis.drf.permissions import BatchTemplateFormWithSchemesPermissions
from gcloud.tasktmpl3.apis.drf.serilaziers.batch_form_with_schemes import (
    BatchTemplateFormResponseSerializer,
    BatchTemplateFormWithSchemesSerializer,
)
from gcloud.tasktmpl3.models import TaskTemplate
from pipeline_web.preview import preview_template_tree_with_schemes

logger = logging.getLogger("root")


class BatchTemplateFormWithSchemesView(APIView):
    permission_classes = [permissions.IsAuthenticated, BatchTemplateFormWithSchemesPermissions]

    @swagger_auto_schema(
        method="POST",
        operation_summary="项目流程批量根据执行方案获取表单数据",
        request_body=BatchTemplateFormWithSchemesSerializer,
        responses={200: BatchTemplateFormResponseSerializer},
    )
    @action(methods=["POST"], detail=False)
    def post(self, request):
        serializer = BatchTemplateFormWithSchemesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        project_id = serializer.data.get("project_id")
        template_list = serializer.data["template_list"]

        # 将项目流程和公共流程分组
        # 同一流程可能被引用多次，各节点的版本、执行方案分别计算。
        selections = {}
        for item in template_list:
            key = (item["template_source"], item["id"])
            selections.setdefault(key, []).append(item)
        project_template_ids = [pk for source, pk in selections if source == PROJECT]
        common_template_ids = [pk for source, pk in selections if source == COMMON]

        # 获取公共流程和项目流程的queryset
        template_queryset = []
        common_template_queryset = []
        if project_template_ids:
            template_queryset = TaskTemplate.objects.select_related("pipeline_template").filter(
                id__in=project_template_ids,
                project_id=project_id,
                project__tenant_id=request.user.tenant_id,
                is_deleted=False,
            )
        if common_template_ids:
            common_template_queryset = (
                CommonTemplate.objects.visible_to(request.user.tenant_id)
                .select_related("pipeline_template")
                .filter(id__in=common_template_ids)
            )
        templates = list(itertools.chain(template_queryset, common_template_queryset))
        pipeline_template_ids = [t.pipeline_template.id for t in templates]

        # 获取各流程对应的执行方案列表
        scheme_queryset = TemplateScheme.objects.filter(template_id__in=pipeline_template_ids).values(
            "template__id", "id", "name", "data"
        )
        scheme_dict = {}
        for scheme in scheme_queryset:
            template_id = scheme.pop("template__id")
            if template_id not in scheme_dict:
                scheme_dict[template_id] = [scheme]
            else:
                scheme_dict[template_id].append(scheme)

        data = {}
        for template in templates:
            source = COMMON if isinstance(template, CommonTemplate) else PROJECT
            forms = data.setdefault(template.id, [])
            # 每组执行方案只加载该节点的指定版本及最新版本，不能合并其他流程的方案。
            previews = dict.fromkeys(
                (version, tuple(item["scheme_id_list"]))
                for item in selections[(source, template.id)]
                for version in (item["version"] or template.version, template.version)
            )
            for version, schemes in previews:
                scheme_id_list = list(schemes)
                try:
                    preview_data = preview_template_tree_with_schemes(template, version, scheme_id_list)
                except Exception as e:
                    message = _(f"请求参数信息失败: 批量获取带执行方案的流程表单失败, 错误信息: {e}, 请重试. 如持续失败可联系管理员处理 | batch form with schemes")
                    logger.error(message)
                    return Response({"result": False, "message": message, "data": {}})
                forms.append(
                    {
                        "form": {**preview_data["pipeline_tree"]["constants"], **preview_data["custom_constants"]},
                        "outputs": preview_data["outputs"],
                        "constants_not_referred": preview_data["constants_not_referred"],
                        "version": preview_data["version"],
                        "is_current": version == template.version,
                        "template_source": source,
                        "scheme_id_list": scheme_id_list,
                        "template_scheme_list": scheme_dict.get(template.pipeline_template.id, []),
                    }
                )

        return Response({"result": True, "data": data, "message": "success"})
