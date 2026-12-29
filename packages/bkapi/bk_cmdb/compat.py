# -*- coding: utf-8 -*-
from django.utils.translation import gettext as _

from .client import Client as GatewayClient

SUPPLIER = "bk_supplier_account"


def _filters_by_supplier(condition):
    if isinstance(condition, (list, tuple)):
        return any(_filters_by_supplier(item) for item in condition)
    if not isinstance(condition, dict):
        return False
    if SUPPLIER in condition or condition.get("field") == SUPPLIER or condition.get("key") == SUPPLIER:
        return True
    # 用户输入的比较值可能恰好是字段名称，不参与规则检查。
    return any(_filters_by_supplier(value) for key, value in condition.items() if key != "value")


def _clean_properties(properties):
    if not isinstance(properties, dict) or SUPPLIER not in properties:
        return properties
    cleaned = properties.copy()
    del cleaned[SUPPLIER]
    if not cleaned:
        raise ValueError(_("配置平台已移除 bk_supplier_account，请选择其他写入属性"))
    return cleaned


def _prepare_params(params, operation):
    if not isinstance(params, dict):
        return params
    result = params.copy()
    if SUPPLIER in result:
        del result[SUPPLIER]
        if operation in ("update_host", "update_module", "update_set") and result.keys() <= {
            "bk_biz_id",
            "bk_set_id",
            "bk_module_id",
            "bk_host_id",
        }:
            raise ValueError(_("配置平台已移除 bk_supplier_account，请选择其他写入属性"))
    for key, value in result.items():
        if (
            key in ("condition", "filter", "filters") or key.endswith(("_filter", "_filters"))
        ) and _filters_by_supplier(value):
            raise ValueError(_("配置平台已移除 bk_supplier_account，请修改筛选条件后重试"))

    fields = result.get("fields")
    if isinstance(fields, (list, tuple)) and SUPPLIER in fields:
        result["fields"] = [field for field in fields if field != SUPPLIER]
        if not result["fields"]:
            raise ValueError(_("配置平台已移除 bk_supplier_account，请选择其他查询字段"))
    for key in ("data", "properties"):
        if key in result:
            result[key] = _clean_properties(result[key])
    if isinstance(result.get("update"), list):
        result["update"] = [
            dict(item, properties=_clean_properties(item["properties"]))
            if isinstance(item, dict) and "properties" in item
            else item
            for item in result["update"]
        ]
    return result


class Client(GatewayClient):
    """在 CMDB SDK 发送前检查动态参数，保留 URL 占位符和租户请求头。"""

    def handle_request(self, operation, context):
        context = context.copy()
        for key in ("data", "params", "json"):
            if key in context:
                context[key] = _prepare_params(context[key], operation.name)
        return super().handle_request(operation, context)
