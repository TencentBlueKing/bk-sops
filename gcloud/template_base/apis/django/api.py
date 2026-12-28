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

import base64
import hashlib
import logging
import traceback
from functools import wraps

import ujson as json
import yaml
from django.db.models import Model
from django.http import HttpResponse, JsonResponse
from django.utils.translation import gettext_lazy as _
from drf_yasg.utils import swagger_auto_schema
from pipeline.models import TemplateRelationship
from rest_framework.decorators import api_view
from rest_framework.request import Request

from gcloud import err_code
from gcloud.common_template.models import CommonTemplate
from gcloud.conf import settings
from gcloud.constants import SYSTEM_TENANT_ID, TENANT_MODE_GLOBAL, TENANT_MODE_SINGLE
from gcloud.contrib.audit.operations import audit_imported_templates
from gcloud.core.models import Project
from gcloud.exceptions import FlowExportError
from gcloud.iam_auth.intercept import iam_intercept
from gcloud.iam_auth.view_interceptors.base_template import YamlExportInterceptor, YamlImportInterceptor
from gcloud.openapi.schema import AnnotationAutoSchema
from gcloud.template_base.apis.django.validators import (
    FileValidator,
    YamlTemplateExportValidator,
    YamlTemplateImportValidator,
)
from gcloud.template_base.domains import TEMPLATE_TYPE_MODEL
from gcloud.template_base.domains.converter_handler import YamlSchemaConverterHandler
from gcloud.template_base.domains.importer import TemplateImporter
from gcloud.template_base.utils import format_import_result_to_response_data, read_template_data_file
from gcloud.utils.dates import time_now_str
from gcloud.utils.decorators import request_validate
from gcloud.utils.strings import string_to_boolean
from gcloud.utils.yaml import NoAliasSafeDumper

logger = logging.getLogger("root")


def _scoped_templates(model, filters):
    if model is CommonTemplate:
        filters = filters.copy()
        return model.objects.visible_to(filters.pop("tenant_id")).filter(**filters)
    return model.objects.filter(**filters)


def base_batch_form(request: Request, template_model_cls: Model, filters: dict):
    """批量获取表单数据统一接口"""
    templates_data = request.data.get("templates")
    template_ids = [int(template["id"]) for template in templates_data]
    versions = {}
    for template in templates_data:
        versions.setdefault(int(template["id"]), []).append(template["version"])

    filters["id__in"] = template_ids
    filters["is_deleted"] = False
    templates = _scoped_templates(template_model_cls, filters)

    data = {
        template.id: [
            {
                "form": template.get_form(),
                "outputs": template.get_outputs(),
                "version": template.version,
                "is_current": True,
            }
        ]
        for template in templates
    }
    for template in templates:
        for version in versions[template.id]:
            data[template.id].append(
                {
                    "form": template.get_form(version),
                    "outputs": template.get_outputs(version),
                    "version": version,
                    "is_current": False,
                }
            )

    return JsonResponse({"result": True, "data": data, "message": "", "code": err_code.SUCCESS.code})


def base_form(request: Request, template_model_cls: object, filters: dict):
    template_id = request.query_params["template_id"]
    version = request.query_params.get("version")

    filters["pk"] = template_id
    filters["is_deleted"] = False

    template = _scoped_templates(template_model_cls, filters).get()

    ctx = {
        "form": template.get_form(version),
        "outputs": template.get_outputs(version),
        "version": version or template.version,
    }

    return JsonResponse({"result": True, "data": ctx, "message": "", "code": err_code.SUCCESS.code})


def base_check_before_import(request: Request, template_model_cls: object, import_args: list):
    r = read_template_data_file(request.FILES["data_file"])

    check_info = template_model_cls.objects.import_operation_check(r["data"]["template_data"], *import_args)

    return JsonResponse({"result": True, "data": check_info, "code": err_code.SUCCESS.code, "message": ""})


def is_full_param_process(template_model_cls: object, project_related: bool):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped_view(request, *args, **kwargs):
            if request.data["is_full"]:
                tenant_id = request.user.tenant_id
                template_filters = {"is_deleted": False}
                if project_related:
                    project_id = kwargs["project_id"]
                    if not Project.objects.filter(id=project_id, tenant_id=tenant_id).exists():
                        return JsonResponse(
                            {
                                "result": False,
                                "message": _("项目不存在或不属于当前租户"),
                                "code": err_code.REQUEST_FORBIDDEN_INVALID.code,
                                "data": None,
                            }
                        )
                    template_filters["project_id"] = project_id
                    template_filters["project__tenant_id"] = tenant_id
                else:
                    template_filters["tenant_id"] = tenant_id

                request.data["template_id_list"] = list(
                    _scoped_templates(template_model_cls, template_filters).values_list("id", flat=True)
                )
            return view_func(request, *args, **kwargs)

        return wrapped_view

    return decorator


def _prepare_yaml_export_templates(view_func):
    @wraps(view_func)
    def wrapped_view(request, *args, **kwargs):
        if request.data.get("is_full"):
            template_type = request.data.get("template_type")
            if template_type not in TEMPLATE_TYPE_MODEL:
                return JsonResponse(
                    {
                        "result": False,
                        "message": _("不支持的模板类型"),
                        "code": err_code.REQUEST_PARAM_INVALID.code,
                        "data": None,
                    }
                )
            tenant_id = request.user.tenant_id
            template_filters = {"is_deleted": False}
            if template_type == "project":
                project_id = request.data.get("project_id")
                if not Project.objects.filter(id=project_id, tenant_id=tenant_id).exists():
                    return JsonResponse(
                        {
                            "result": False,
                            "message": _("项目不存在或不属于当前租户"),
                            "code": err_code.REQUEST_FORBIDDEN_INVALID.code,
                            "data": None,
                        }
                    )
                template_filters["project_id"] = project_id
                template_filters["project__tenant_id"] = tenant_id
            else:
                template_filters["tenant_id"] = tenant_id
            request.data["template_id_list"] = list(
                _scoped_templates(TEMPLATE_TYPE_MODEL[template_type], template_filters).values_list("id", flat=True)
            )
        return view_func(request, *args, **kwargs)

    return wrapped_view


def base_export_templates(request: Request, template_model_cls: object, file_prefix: str, **kwargs):
    data = request.data
    template_id_list = data["template_id_list"]

    # wash
    try:
        templates_data = json.loads(
            json.dumps(
                template_model_cls.objects.export_templates(
                    template_id_list, is_full=request.data.get("is_full") or False, **kwargs
                ),
                sort_keys=True,
            )
        )
    except FlowExportError as e:
        return JsonResponse({"result": False, "message": str(e), "code": err_code.UNKNOWN_ERROR.code, "data": None})

    data_string = (json.dumps(templates_data, sort_keys=True) + settings.TEMPLATE_DATA_SALT).encode("utf-8")
    digest = hashlib.md5(data_string).hexdigest()

    file_data = base64.b64encode(
        json.dumps({"template_data": templates_data, "digest": digest}, sort_keys=True).encode("utf-8")
    )
    filename = "bk_sops_%s_%s.dat" % (file_prefix, time_now_str())
    response = HttpResponse()
    response["Content-Disposition"] = "attachment; filename=%s" % filename
    response["mimetype"] = "application/octet-stream"
    response["Content-Type"] = "application/octet-stream"
    response.write(file_data)
    return response


def base_import_templates(request: Request, template_model_cls: object, import_kwargs: dict):
    f = request.FILES["data_file"]
    override = string_to_boolean(request.POST["override"])

    r = read_template_data_file(f)
    templates_data = r["data"]["template_data"]

    try:
        import_result = template_model_cls.objects.import_templates(
            template_data=templates_data,
            override=override,
            operator=request.user.username,
            check_info=getattr(request, "dat_import_check", None),
            **import_kwargs,
        )
    except Exception:
        logger.error(traceback.format_exc())
        message = _("流程导入失败: 文件解析异常, 可能内容不合法. 请重试或联系管理员处理 | base_import_templates")
        logger.error(message)
        return JsonResponse(
            {
                "result": False,
                "message": message,
                "code": err_code.UNKNOWN_ERROR.code,
                "data": None,
            }
        )

    audit_imported_templates(request.user.username, template_model_cls, import_result)
    return JsonResponse(format_import_result_to_response_data(import_result))


@swagger_auto_schema(methods=["post"], auto_schema=AnnotationAutoSchema)
@api_view(["POST"])
@request_validate(FileValidator)
def upload_and_check_yaml_templates(request: Request):
    """
    上传Yaml格式模版文件并进行数据检查

    body: data
    {
        "data_file(required)": "Yaml格式模板数据文件(file)"
    }

    return: 上传检查结果
    {
        "yaml_docs": [
            {
                "schema_version":  "schema版本",
                "meta": "传入模版的meta数据(dict)",
                "spec": "传入模版的spec数据(dict)"
            }
        ],
        "relationship": {
            "template_id": [
                {
                    "id": "父流程ID",
                    "name": "父流程名称"
                }
            ]
        },
        "error": {
            "file(非固定字段)": ["对应YAML文件结构错误信息"],
            "template_id(非固定字段)": ["对应流程配置错误信息"]
        }
    }
    """
    f = request.data.get("data_file")
    yaml_schema_handler = YamlSchemaConverterHandler("v1")
    load_yaml_result = yaml_schema_handler.load_yaml_docs(f)
    if not load_yaml_result["result"]:
        return JsonResponse({**load_yaml_result, "code": err_code.UNKNOWN_ERROR.code})
    yaml_docs = load_yaml_result["data"]
    try:
        validate_result = yaml_schema_handler.converter.validate_data(yaml_docs)
    except Exception as e:
        logger.exception("[upload_and_check_yaml_templates]: {}".format(e))
        return JsonResponse({"result": False, "code": err_code.UNKNOWN_ERROR.code, "data": {}, "message": e})

    # 组装前端所需的关系数据
    relations = {}
    validate_errors = validate_result["message"]
    if "file" not in validate_errors:
        for template_id, template_data in validate_result["data"].items():
            for node in template_data["spec"]["nodes"]:
                if node.get("type") == "SubProcess" and node.get("template_id"):
                    relations.setdefault(node.get("template_id"), []).append(
                        {"id": template_id, "name": template_data["meta"].get("name", "")}
                    )

    return JsonResponse(
        {
            "result": True,
            "code": err_code.SUCCESS.code,
            "data": {"yaml_docs": yaml_docs, "relations": relations, "error": validate_errors},
            "message": "",
        }
    )


@swagger_auto_schema(methods=["post"], auto_schema=AnnotationAutoSchema)
@api_view(["POST"])
@request_validate(YamlTemplateImportValidator)
@iam_intercept(YamlImportInterceptor())
def import_yaml_templates(request: Request):
    """
    通过Yaml格式数据文件导入流程

    body: data
    {
        "data_file(required)": "Yaml格式模板数据文件(file)",
        "template_type(required)": "导入流程类型：project/common",
        "project_id": "项目ID(当template_type=project时必填)",
        "override_mappings": "文件中流程id和所要替换的流程id的映射关系(dict)",
        "refer_mappings": "文件中流程id和所要引用的流程配置的映射关系(dict)",
        "template_kwargs": "流程需要的其他创建参数(dict)"
    }

    return: 导入结果
    {
        "result": "是否导入成功，成功则读取data字段，失败则读取message字段(bool)",
        "data": {
            "template_id": {
                "result": "Yaml文件中对应流程是否导入成功",
                "message": "导入结果信息"
            }
        },
        "message": "导入失败时详情信息，返回dict类型时格式如data字段(str/dict)"
    }
    """
    f = request.data.get("data_file")
    override_mappings = request.data.get("override_mappings") or {}
    refer_mappings = request.data.get("refer_mappings") or {}
    template_type = request.data.get("template_type")
    project_id = request.data.get("project_id")
    template_kwargs = request.data.get("template_kwargs") or {}
    tenant_modes = request.data.get("tenant_modes") or {}

    tenant_id = request.user.tenant_id
    bk_biz_id = None
    if template_type == "project" and project_id:
        project = Project.objects.filter(id=project_id, tenant_id=tenant_id).only("bk_biz_id").first()
        if not project:
            return JsonResponse(
                {
                    "result": False,
                    "data": None,
                    "message": _("项目不存在或不属于当前租户"),
                    "code": err_code.REQUEST_FORBIDDEN_INVALID.code,
                }
            )
        template_kwargs.update({"project_id": int(project_id)})
        bk_biz_id = project.bk_biz_id
    elif template_type == "common":
        # 后端强制校验：仅 system 租户可导入 global，防止绕过前端直接构造请求
        if not isinstance(tenant_modes, dict) or any(
            mode not in (TENANT_MODE_SINGLE, TENANT_MODE_GLOBAL) for mode in tenant_modes.values()
        ):
            return JsonResponse({"result": False, "message": _("租户范围无效"), "code": err_code.REQUEST_PARAM_INVALID.code})
        if TENANT_MODE_GLOBAL in tenant_modes.values() and request.user.tenant_id != SYSTEM_TENANT_ID:
            return JsonResponse(
                {
                    "result": False,
                    "data": None,
                    "message": _("仅 system 租户可将公共流程导入为全租户模式"),
                    "code": err_code.UNKNOWN_ERROR.code,
                }
            )
        # 后端强制校验：仅 system 租户可覆盖导入 global 流程，防止越权篡改 global 内容与更新人
        if request.user.tenant_id != SYSTEM_TENANT_ID and override_mappings:
            global_override_ids = CommonTemplate.objects.filter(
                id__in=list(override_mappings.values()), tenant_mode=TENANT_MODE_GLOBAL, is_deleted=False
            ).values_list("id", flat=True)
            if global_override_ids:
                return JsonResponse(
                    {
                        "result": False,
                        "data": None,
                        "message": _("仅 system 租户可覆盖导入全租户流程"),
                        "code": err_code.UNKNOWN_ERROR.code,
                    }
                )
    convertor_handler = YamlSchemaConverterHandler("v1")
    load_yaml_result = convertor_handler.load_yaml_docs(f)
    if not load_yaml_result["result"]:
        return JsonResponse(load_yaml_result)

    yaml_docs = load_yaml_result["data"]
    try:
        convert_result = convertor_handler.reconvert(yaml_docs)
    except Exception as e:
        logger.exception("[import_yaml_templates] error: {}".format(e))
        message = _(f"流程导入失败: 文件解析异常: {e}, 可能内容不合法. 请重试或联系管理员处理 | import_yaml_templates")
        logger.error(message)
        return JsonResponse({"result": False, "data": None, "message": message})

    if not convert_result["result"]:
        return JsonResponse({"result": False, "data": None, "message": convert_result["message"]})

    template_order = convert_result["data"]["template_order"]
    templates = convert_result["data"]["templates"]
    import_data = []
    for template_id in template_order:
        # 每个流程独立拷贝一份 template_kwargs，避免多个流程共用同一引用导致租户信息互相污染
        per_template_kwargs = dict(template_kwargs)
        if template_type == "common":
            # 新建流程按 tenant_modes 逐流程写入租户；覆盖流程走 manager.update，不读取该参数，tenant_mode 天然冻结
            mode = tenant_modes.get(template_id, TENANT_MODE_SINGLE)
            if mode == TENANT_MODE_GLOBAL:
                per_template_kwargs.update({"tenant_id": SYSTEM_TENANT_ID, "tenant_mode": TENANT_MODE_GLOBAL})
            else:
                per_template_kwargs.update({"tenant_id": request.user.tenant_id, "tenant_mode": TENANT_MODE_SINGLE})
        import_data.append(
            {
                "name": templates[template_id]["name"],
                "description": templates[template_id]["description"],
                "pipeline_tree": templates[template_id]["tree"],
                "override_template_id": override_mappings.get(template_id),
                "refer_template_config": refer_mappings.get(template_id),
                "template_kwargs": per_template_kwargs,
                "id": template_id,
            }
        )

    importer = TemplateImporter(TEMPLATE_TYPE_MODEL[template_type])
    try:
        import_result = importer.import_template(
            request.user.username, import_data, project_id, bk_biz_id, tenant_id=tenant_id
        )
    except Exception as e:
        logger.exception("[import_yaml_templates] error: {}".format(e))
        return JsonResponse({"result": False, "data": None, "message": e})

    results = [{"result": result["result"], "message": result["message"]} for result in import_result["data"]]
    if all([data["result"] for data in results]):
        result = {
            "result": True,
            "data": {template_id: results[idx] for idx, template_id in enumerate(template_order)},
            "message": "",
        }
    else:
        result = {
            "result": False,
            "data": None,
            "message": {template_id: results[idx] for idx, template_id in enumerate(template_order)},
        }
    return JsonResponse(result)


@swagger_auto_schema(methods=["post"], auto_schema=AnnotationAutoSchema)
@api_view(["POST"])
@request_validate(YamlTemplateExportValidator)
@_prepare_yaml_export_templates
@iam_intercept(YamlExportInterceptor())
def export_yaml_templates(request: Request):
    """
    导出Yaml格式的流程文件

    成功为HttpResponse(下载文件)
    失败为JsonResponse（打印message)

    body: data
    {
        "template_id_list(required)": "导出的流程id列表(list)",
        "template_type(required)": "流程类型: project/common",
        "project_id": "当流程类型为project时必填",
        "is_full(required)": "是否导出全部模板，该参数优先级大于 template_id_list(bool)"
    }
    """
    template_ids = request.data["template_id_list"]
    template_type = request.data["template_type"]
    project_id = request.data["project_id"] if template_type == "project" else None
    is_full = request.data["is_full"]
    tenant_id = request.user.tenant_id

    if template_type not in TEMPLATE_TYPE_MODEL:
        return JsonResponse(
            {
                "result": False,
                "message": _("不支持的模板类型"),
                "code": err_code.REQUEST_PARAM_INVALID.code,
                "data": None,
            }
        )

    tenant_filters = {"is_deleted": False}
    if template_type == "project":
        if not Project.objects.filter(id=project_id, tenant_id=tenant_id).exists():
            return JsonResponse(
                {
                    "result": False,
                    "message": _("项目不存在或不属于当前租户"),
                    "code": err_code.REQUEST_FORBIDDEN_INVALID.code,
                    "data": None,
                }
            )
        tenant_filters["project_id"] = project_id
        tenant_filters["project__tenant_id"] = tenant_id
    else:
        tenant_filters["tenant_id"] = tenant_id

    if is_full:
        template_ids = list(
            _scoped_templates(TEMPLATE_TYPE_MODEL[template_type], tenant_filters).values_list("id", flat=True)
        )
    else:
        try:
            requested_ids = {int(tid) for tid in template_ids}
        except (TypeError, ValueError):
            return JsonResponse(
                {
                    "result": False,
                    "message": _("流程模板 ID 格式无效"),
                    "code": err_code.REQUEST_PARAM_INVALID.code,
                    "data": None,
                }
            )
        allowed_ids = set(
            _scoped_templates(TEMPLATE_TYPE_MODEL[template_type], tenant_filters)
            .filter(id__in=requested_ids)
            .values_list("id", flat=True)
        )
        if not requested_ids or not requested_ids.issubset(allowed_ids):
            return JsonResponse(
                {
                    "result": False,
                    "message": _("包含不存在或不属于当前范围的流程模板"),
                    "code": err_code.REQUEST_FORBIDDEN_INVALID.code,
                    "data": None,
                }
            )
        template_ids = list(requested_ids)

    converter_handler = YamlSchemaConverterHandler("v1")
    export_kwargs = {"project_id": project_id, "for_yaml": True}
    if template_type == "common":
        export_kwargs["tenant_id"] = tenant_id
    try:
        templates_data = TEMPLATE_TYPE_MODEL[template_type].objects.export_templates(template_ids, **export_kwargs)
        convert_result = converter_handler.convert(templates_data)
    except FlowExportError as e:
        logger.exception("[export_yaml_templates] convert yaml file error: {}".format(e))
        return JsonResponse({"result": False, "message": str(e), "data": None})

    if convert_result["result"] is False:
        logger.error("[export_yaml_templates] convert yaml error with message: {}".format(convert_result["message"]))
        return JsonResponse(convert_result)

    yaml_data = convert_result["data"]
    file_data = yaml.dump_all(yaml_data, allow_unicode=True, sort_keys=False, Dumper=NoAliasSafeDumper)
    filename = "bk_sops_%s_%s.yaml" % (project_id or template_type, time_now_str())
    response = HttpResponse()
    response["Content-Disposition"] = "attachment; filename=%s" % filename
    response["mimetype"] = "application/octet-stream"
    response["Content-Type"] = "application/octet-stream"
    response.write(file_data)
    return response


def base_template_parents(request: Request, template_model_cls: object, filters: dict):
    filters["id"] = request.query_params["template_id"]
    qs = _scoped_templates(template_model_cls, filters).only("pipeline_template_id")

    if len(qs) != 1:
        message = _(f"流程导入失败: 文件解析异常, 可能内容不合法. 请重试或联系管理员处理, 根据过滤条件: {filters}, 找到{len(qs)}条数据 | base_template_parents")
        logger.error(message)
        return JsonResponse(
            {
                "result": False,
                "message": message,
                "code": err_code.REQUEST_PARAM_INVALID.code,
                "data": None,
            }
        )

    pipeline_id = qs[0].pipeline_template_id

    rel_list = TemplateRelationship.objects.filter(descendant_template_id=pipeline_id)
    parents = template_model_cls.objects
    if template_model_cls is CommonTemplate:
        parents = parents.visible_to(request.user.tenant_id)
    pipeline_id_map = {
        t.pipeline_template_id: {"id": t.id, "name": t.pipeline_template.name}
        for t in parents.filter(pipeline_template_id__in=[rel.ancestor_template_id for rel in rel_list]).only(
            "id", "pipeline_template__name", "pipeline_template_id"
        )
    }
    data = [
        {
            "template_id": pipeline_id_map[rel.ancestor_template_id]["id"],
            "template_name": pipeline_id_map[rel.ancestor_template_id]["name"],
            "subprocess_node_id": rel.subprocess_node_id,
            "version": rel.version,
            "always_use_latest": rel.always_use_latest,
        }
        for rel in rel_list
        if rel.ancestor_template_id in pipeline_id_map
    ]

    return JsonResponse({"result": True, "message": "success", "code": err_code.SUCCESS.code, "data": data})
