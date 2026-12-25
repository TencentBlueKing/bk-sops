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

import yaml
from apigw_manager.apigw.decorators import apigw_require
from blueapps.account.decorators import login_exempt
from django.views.decorators.http import require_GET

from gcloud import err_code
from gcloud.apigw.decorators import (
    compact_apigw_response,
    mark_request_whether_is_trust,
    project_inject,
    return_json_response,
)
from gcloud.apigw.serializers import IncludeTemplateSerializer
from gcloud.apigw.views.utils import format_template_data, process_pipeline_constants
from gcloud.common_template.models import CommonTemplate
from gcloud.constants import NON_COMMON_TEMPLATE_TYPES, PROJECT
from gcloud.exceptions import FlowExportError
from gcloud.iam_auth.intercept import iam_intercept
from gcloud.iam_auth.view_interceptors.apigw import GetTemplateInfoInterceptor
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.template_base.domains.converter_handler import YamlSchemaConverterHandler
from gcloud.utils.pipeline_tree_trimmer import trim_pipeline_tree
from gcloud.utils.webhook import get_webhook_configs
from gcloud.utils.yaml import NoAliasSafeDumper

logger = logging.getLogger("root")


@login_exempt
@require_GET
@apigw_require
@compact_apigw_response(trim_fields={"pipeline_tree": trim_pipeline_tree})
@return_json_response
@mark_request_whether_is_trust
@project_inject
@iam_intercept(GetTemplateInfoInterceptor())
def get_template_info(request, template_id, project_id):
    project = request.project
    tenant_id = request.user.tenant_id
    serializer = IncludeTemplateSerializer(data=request.GET)
    if not serializer.is_valid():
        return {"result": False, "message": serializer.errors, "code": err_code.REQUEST_PARAM_INVALID.code}
    template_source = request.GET.get("template_source", PROJECT)
    include_subprocess = serializer.validated_data["include_subprocess"]
    include_constants = serializer.validated_data["include_constants"]
    include_executor_proxy = serializer.validated_data["include_executor_proxy"]
    include_notify = serializer.validated_data["include_notify"]
    include_webhook = serializer.validated_data["include_webhook"]
    unfold_subprocess = serializer.validated_data["unfold_subprocess"]
    if template_source in NON_COMMON_TEMPLATE_TYPES:
        try:
            tmpl = TaskTemplate.objects.select_related("pipeline_template").get(
                id=template_id, project_id=project.id, is_deleted=False, project__tenant_id=tenant_id
            )
        except TaskTemplate.DoesNotExist:
            result = {
                "result": False,
                "message": "template[id={template_id}] of project[project_id={project_id}, biz_id={biz_id}] "
                "does not exist".format(
                    template_id=template_id,
                    project_id=project.id,
                    biz_id=project.bk_biz_id,
                ),
                "code": err_code.CONTENT_NOT_EXIST.code,
            }
            return result
    else:
        try:
            tmpl = CommonTemplate.objects.select_related("pipeline_template").get(
                id=template_id, is_deleted=False, tenant_id=tenant_id
            )
        except CommonTemplate.DoesNotExist:
            result = {
                "result": False,
                "message": "common template[id={template_id}] does not exist".format(template_id=template_id),
                "code": err_code.CONTENT_NOT_EXIST.code,
            }
            return result

    try:
        data = format_template_data(
            tmpl,
            project,
            include_subprocess,
            include_executor_proxy=include_executor_proxy,
            include_notify=include_notify,
            unfold_subprocess=unfold_subprocess,
        )
    except Exception as e:
        logger.exception("[get_template_info] format_template_data error: template_id=%s", template_id)
        return {
            "result": False,
            "message": "format_template_data failed: {}".format(str(e)),
            "code": err_code.UNKNOWN_ERROR.code,
        }
    if include_constants:
        data["template_constants"] = process_pipeline_constants(data["pipeline_tree"])

    output_format = serializer.validated_data["format"]
    if output_format == "yaml":
        template_model_cls = TaskTemplate if template_source in NON_COMMON_TEMPLATE_TYPES else CommonTemplate
        export_kwargs = {}
        if template_source in NON_COMMON_TEMPLATE_TYPES:
            export_kwargs["project_id"] = project.id
        try:
            templates_data = template_model_cls.objects.export_templates([int(template_id)], **export_kwargs)
            convert_result = YamlSchemaConverterHandler("v1").convert(templates_data)
        except FlowExportError as e:
            logger.exception("[get_template_info] export yaml failed: template_id=%s", template_id)
            return {
                "result": False,
                "message": "export yaml failed: {}".format(str(e)),
                "code": err_code.UNKNOWN_ERROR.code,
            }
        except Exception as e:
            logger.exception("[get_template_info] convert yaml failed: template_id=%s", template_id)
            return {
                "result": False,
                "message": "convert yaml failed: {}".format(str(e)),
                "code": err_code.UNKNOWN_ERROR.code,
            }

        if not convert_result["result"]:
            return {
                "result": False,
                "message": "convert yaml failed: {}".format(convert_result["message"]),
                "code": err_code.UNKNOWN_ERROR.code,
            }

        data["pipeline_tree"] = yaml.dump_all(
            convert_result["data"], allow_unicode=True, sort_keys=False, Dumper=NoAliasSafeDumper
        )
    if template_source in NON_COMMON_TEMPLATE_TYPES and include_webhook:
        webhook_result = get_webhook_configs(scope_code=str(template_id), expose_sensitive=False)
        if not webhook_result["result"]:
            return {
                "result": False,
                "message": webhook_result["message"],
                "code": err_code.UNKNOWN_ERROR.code,
            }
        webhook_config = webhook_result["data"]
        data["enable_webhook"] = webhook_config.pop("enable_webhook", False)
        data["webhook_configs"] = webhook_config

    return {
        "result": True,
        "data": data,
        "code": err_code.SUCCESS.code,
    }
