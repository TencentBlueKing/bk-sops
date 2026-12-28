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

import copy
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from threading import RLock
from urllib.parse import urlsplit

from cachetools import TTLCache, cached
from django.conf import settings
from django.urls import reverse
from redis.exceptions import RedisError

from gcloud.core.utils.sites.open.tenant_tools import get_current_tenant_id
from gcloud.plugin_gateway.constants import (
    PLUGIN_GATEWAY_ALL_CATEGORY,
    PLUGIN_SOURCE_BUILTIN,
    PLUGIN_SOURCE_THIRD_PARTY,
    RUNNING_STATUS_VALUE,
    UNIFORM_API_WRAPPER_VERSION,
    decode_plugin_id,
)
from gcloud.plugin_gateway.exceptions import PluginGatewaySourceUnavailableError, PluginGatewayVersionNotFoundError
from gcloud.plugin_gateway.models import PluginGatewaySourceConfig
from gcloud.plugin_gateway.services.builtin_catalog import BuiltinCatalogService
from gcloud.plugin_gateway.services.context import PluginGatewayContextService
from gcloud.plugin_gateway.services.form_schema import build_structured_form_schema, convert_json_schema_fields
from gcloud.plugin_gateway.services.native_forms import build_third_party_forms
from plugin_service import env
from plugin_service.conf import PLUGIN_DISTRIBUTOR_NAME
from plugin_service.exceptions import PluginServiceException
from plugin_service.plugin_client import PluginServiceApiClient

logger = logging.getLogger("root")


class PluginGatewayCatalogService:
    POLLING_STATUS_KEY = "data.status"
    THIRD_PARTY_LIST_PAGE_SIZE = 200
    THIRD_PARTY_META_WORKERS = 8
    _META_EXECUTOR = ThreadPoolExecutor(max_workers=THIRD_PARTY_META_WORKERS)
    _PENDING_META = {}
    _META_LOCK = RLock()
    _CATALOG_LOCK = RLock()
    _LIST_REQUEST_OPTIONS = {"timeout": (3, 10), "non_retry_statuses": (400, 401, 403, 404, 405, 410, 422)}
    APIGW_BACKEND_PATH_PREFIX = "/apigw"
    _THIRD_PARTY_REFERENCE_CACHE = TTLCache(maxsize=128, ttl=60)
    _THIRD_PARTY_REFERENCE_CACHE_LOCK = RLock()

    @classmethod
    def get_categories(cls, plugin_source=None):
        categories = {}
        if not plugin_source or plugin_source == PLUGIN_SOURCE_BUILTIN:
            for plugin in BuiltinCatalogService.list_plugins():
                category = cls._stringify(plugin.get("category"))
                if category:
                    categories.setdefault(category, category)

        if not plugin_source or plugin_source == PLUGIN_SOURCE_THIRD_PARTY:
            tag_result = PluginServiceApiClient.get_plugin_tags_list()
            if tag_result.get("result") and isinstance(tag_result.get("data"), list):
                for tag in tag_result["data"]:
                    category = cls._stringify(tag.get("code_name"))
                    if category:
                        categories.setdefault(category, cls._stringify(tag.get("name")) or category)

        return [dict(PLUGIN_GATEWAY_ALL_CATEGORY)] + [
            {"id": category, "name": categories[category]} for category in sorted(categories)
        ]

    @classmethod
    def get_plugin_list(cls, request):
        meta = {"total": 0, "apis": []}
        plugin_source = request.GET.get("plugin_source")
        category = request.GET.get("category")
        keyword = request.GET.get("key", "").strip().casefold()
        for item in cls._list_plugins(plugin_source=plugin_source, category=category, keyword=keyword):
            if plugin_source and item.get("plugin_source") != plugin_source:
                continue

            if category and category != PLUGIN_GATEWAY_ALL_CATEGORY["id"] and item.get("category") != category:
                continue

            if keyword and not any(
                keyword in cls._stringify(item.get(field)).casefold() for field in ("id", "name", "plugin_code")
            ):
                continue

            item = dict(item)
            item.setdefault("category_name", item.get("category", ""))
            detail_url = cls._build_public_api_url(
                request,
                "apigw_plugin_gateway_detail",
                kwargs={"plugin_id": item["id"]},
            )
            item["meta_url_template"] = "{}?version={{version}}".format(detail_url)
            meta["apis"].append(item)
        meta["total"] = len(meta["apis"])
        return meta

    @classmethod
    def get_plugin_detail(
        cls,
        request,
        plugin_id,
        version=None,
        source_config=None,
        scope_type=None,
        scope_value=None,
        operator="",
    ):
        plugin = cls.get_plugin_reference(plugin_id)
        if plugin is None:
            return None

        selected_version = version or plugin.get("default_version")
        if selected_version not in plugin.get("versions", []):
            raise PluginGatewayVersionNotFoundError(
                "plugin({}) version({}) is not available".format(plugin_id, selected_version)
            )

        if plugin["plugin_source"] == PLUGIN_SOURCE_BUILTIN:
            detail_schema = BuiltinCatalogService.get_plugin_detail(plugin["plugin_code"], selected_version)
            inputs = detail_schema.get("inputs", [])
            outputs = detail_schema.get("outputs", [])
            output_schema = detail_schema.get("output_schema", {})
            form_schema = detail_schema.get("form_schema")
            forms = detail_schema.get("forms") or {"input": None, "output": None}
        else:
            detail_schema = cls._get_plugin_detail_schema(plugin["plugin_code"], selected_version)
            inputs = convert_json_schema_fields(
                detail_schema.get("inputs"),
                required=detail_schema.get("inputs", {}).get("required", []),
            )
            # 保留根级 definitions、$defs 和约束，字段中的本地 $ref 以该文档为根。
            raw_outputs = detail_schema.get("outputs")
            output_schema = copy.deepcopy(raw_outputs) if isinstance(raw_outputs, dict) else {}
            outputs = convert_json_schema_fields(output_schema, required=[], include_schema=True)
            provider_forms = detail_schema.get("forms") if isinstance(detail_schema.get("forms"), dict) else {}
            form_schema = build_structured_form_schema(detail_schema.get("inputs"), provider_forms.get("renderform"))
            forms = build_third_party_forms(plugin["plugin_code"], detail_schema)

        detail = {
            "id": plugin["id"],
            "name": plugin["name"],
            "plugin_source": plugin["plugin_source"],
            "plugin_code": plugin["plugin_code"],
            "plugin_version": selected_version,
            "version": UNIFORM_API_WRAPPER_VERSION,
            "wrapper_version": plugin["wrapper_version"],
            "description": plugin.get("description", ""),
            "desc": plugin.get("description", ""),
            "methods": ["POST"],
            "inputs": inputs,
            "outputs": outputs,
            "output_schema": output_schema,
            "forms": forms,
            "polling": {
                "url": "",
                "task_tag_key": "open_plugin_run_id",
                "success_tag": {"key": cls.POLLING_STATUS_KEY, "value": "SUCCEEDED", "data_key": "data.outputs"},
                "fail_tag": {"key": cls.POLLING_STATUS_KEY, "value": "FAILED", "msg_key": "data.error_message"},
                "running_tag": {"key": cls.POLLING_STATUS_KEY, "value": RUNNING_STATUS_VALUE},
            },
        }
        if form_schema is not None:
            detail["form_schema"] = form_schema
        if source_config is not None:
            detail["form_context"] = PluginGatewayContextService.resolve_form_context(
                source_config=source_config,
                scope_type=scope_type,
                scope_value=scope_value,
                plugin_source=plugin["plugin_source"],
                plugin_code=plugin["plugin_code"],
            )
            logger.info(
                "[plugin_gateway] resolve detail form context source_key=%s plugin_id=%s plugin_version=%s "
                "scope_type=%s scope_value=%s operator=%s",
                source_config.source_key,
                plugin_id,
                selected_version,
                scope_type,
                scope_value,
                operator,
            )
        detail["url"] = cls._build_public_api_url(request, "apigw_plugin_gateway_run_create")
        detail["polling"]["url"] = cls._build_public_api_url(request, "apigw_plugin_gateway_run_status")
        return detail

    @classmethod
    def _list_plugins(cls, plugin_source=None, category=None, keyword=""):
        filters = {}
        if category and category != PLUGIN_GATEWAY_ALL_CATEGORY["id"]:
            filters["category"] = category
        if keyword:
            filters["keyword"] = keyword
        if plugin_source == PLUGIN_SOURCE_BUILTIN:
            plugins = BuiltinCatalogService.list_plugins()
        elif plugin_source == PLUGIN_SOURCE_THIRD_PARTY:
            plugins = cls._list_third_party_plugins(**filters)
        else:
            plugins = BuiltinCatalogService.list_plugins() + cls._list_third_party_plugins(**filters)

        plugins = cls._filter_do_not_open_plugins(plugins)
        return sorted(plugins, key=lambda item: (item["name"], item["id"]))

    @classmethod
    def _list_third_party_plugins(cls, category=None, keyword=""):
        plugin_entries = []
        for plugin in cls._get_catalog_entries():
            # 无标签时分类由插件 meta 决定，仍需参与最终过滤。
            tag = plugin.get("tag_info")
            code_name = cls._stringify(tag.get("code_name")) if isinstance(tag, dict) else ""
            if category and code_name and code_name != category:
                continue
            if keyword and not any(keyword in cls._stringify(plugin[k]).casefold() for k in ("code", "name")):
                continue
            plugin_entries.append(plugin)

        plugin_metas = [cls._submit_plugin_meta(p["code"]) for p in plugin_entries]
        plugins = []
        for plugin, future in zip(plugin_entries, plugin_metas):
            plugin_reference = cls._build_third_party_plugin_reference(plugin, future.result())
            if plugin_reference:
                plugins.append(plugin_reference)

        return sorted(plugins, key=lambda item: (item["name"], item["id"]))

    @classmethod
    def _get_catalog_entries(cls):
        # 只共享部署清单。禁用名单、分类、搜索和访问地址始终按当次请求计算。
        redis = getattr(settings, "redis_inst", None)
        if env.USE_PLUGIN_SERVICE != "1":
            return cls._get_third_party_plugin_entries()
        if redis is None:
            return cls._load_catalog_entries()

        key = "plugin_gateway:catalog:v2:{}:{}:{}:{}:{}:{}".format(
            get_current_tenant_id(),
            settings.APP_CODE,
            settings.ENVIRONMENT,
            env.APIGW_ENVIRONMENT,
            env.PAASV3_APIGW_API_HOST,
            PLUGIN_DISTRIBUTOR_NAME,
        )
        entries = None
        try:
            with cls._CATALOG_LOCK:
                # 同进程等待者不必反复竞争分布式锁。
                cached_entries = redis.get(key)
                if cached_entries is not None:
                    return json.loads(cached_entries)
                with redis.lock(key + ":lock", timeout=75, blocking_timeout=60):
                    cached_entries = redis.get(key)
                    if cached_entries is not None:
                        return json.loads(cached_entries)
                    entries = cls._load_catalog_entries()
                    redis.setex(key, 60, json.dumps(entries))
                    return entries
        except (RedisError, json.JSONDecodeError):
            logger.warning("[plugin_gateway] catalog cache unavailable", exc_info=True)
            return entries if entries is not None else cls._load_catalog_entries()

    @classmethod
    def _load_catalog_entries(cls):
        try:
            return cls._get_deployed_entries()
        except Exception:
            logger.warning("[plugin_gateway] batch deployment query failed, using plugin list", exc_info=True)
            return cls._get_third_party_plugin_entries()

    @classmethod
    def _get_deployed_entries(cls):
        size = cls.THIRD_PARTY_LIST_PAGE_SIZE

        tenant_id = get_current_tenant_id()

        def get_page(offset):
            result = PluginServiceApiClient.get_plugin_detail_list(
                limit=size,
                offset=offset,
                distributor_code_name=PLUGIN_DISTRIBUTOR_NAME,
                include_addresses=0,
                tenant_id=tenant_id,
                request_options={"timeout": (3, 15), "retry": False},
            )
            if not result.get("result"):
                raise PluginGatewaySourceUnavailableError("batch plugin query failed")
            data = result["data"]
            total, items = data["count"], data["plugins"]
            if (
                type(total) is not int
                or total < 0
                or not isinstance(items, list)
                or len(items) != min(size, total - offset)
            ):
                raise PluginGatewaySourceUnavailableError("invalid batch plugin page")
            return total, items

        total, first_page = get_page(0)
        items = list(first_page)
        if total > size:
            with ThreadPoolExecutor(max_workers=4) as executor:
                for count, page in executor.map(get_page, range(size, total, size)):
                    if count != total:
                        raise PluginGatewaySourceUnavailableError("batch plugin count changed")
                    items.extend(page)

        entries = []
        seen = set()
        for item in items:
            plugin = item["plugin"]
            code = plugin["code"]
            deployed = item["deployed_statuses"][env.APIGW_ENVIRONMENT]["deployed"]
            if not code or code in seen or type(deployed) is not bool or "tag_info" not in plugin:
                raise PluginGatewaySourceUnavailableError("invalid batch plugin detail")
            seen.add(code)
            if deployed:
                entries.append({"code": code, "name": plugin["name"], "tag_info": plugin["tag_info"]})
        return entries

    @classmethod
    def _get_third_party_plugin_entries(cls, search_term=None):
        plugins = []
        offset = 0
        expected_total = None

        while True:
            request_kwargs = {
                "limit": cls.THIRD_PARTY_LIST_PAGE_SIZE,
                "offset": offset,
                "distributor_code_name": PLUGIN_DISTRIBUTOR_NAME,
            }
            if search_term:
                request_kwargs["search_term"] = search_term
            result = PluginServiceApiClient.get_plugin_list(**request_kwargs)
            if not result.get("result"):
                raise PluginGatewaySourceUnavailableError(result.get("message", "query plugin list failed"))

            data = result.get("data") or {}
            page_plugins = data.get("plugins")
            total = data.get("count")
            if not isinstance(page_plugins, list) or type(total) is not int or total < 0:
                raise PluginGatewaySourceUnavailableError("query plugin list returned invalid pagination data")
            if expected_total is None:
                expected_total = total
            elif total != expected_total:
                raise PluginGatewaySourceUnavailableError("plugin list count changed during pagination")

            plugins.extend(page_plugins)
            if len(plugins) == expected_total:
                break
            if len(plugins) > expected_total or len(page_plugins) != cls.THIRD_PARTY_LIST_PAGE_SIZE:
                raise PluginGatewaySourceUnavailableError("query plugin list returned incomplete pagination data")

            offset += cls.THIRD_PARTY_LIST_PAGE_SIZE

        return plugins

    @classmethod
    def _build_third_party_plugin_reference(cls, plugin, meta):
        if not meta:
            return None

        versions = meta.get("versions") or []
        if not versions:
            return None

        # bk-plugin-framework returns versions in descending order.
        latest_version = versions[0]
        tag_info = plugin.get("tag_info") if isinstance(plugin.get("tag_info"), dict) else {}
        category = (
            cls._stringify(tag_info.get("code_name"))
            or meta.get("group")
            or meta.get("category")
            or meta.get("tag")
            or PLUGIN_SOURCE_THIRD_PARTY
        )
        category_name = cls._stringify(tag_info.get("name")) or category
        return {
            "id": plugin["code"],
            "name": plugin["name"],
            "plugin_source": PLUGIN_SOURCE_THIRD_PARTY,
            "plugin_code": plugin["code"],
            "group": category,
            "wrapper_version": UNIFORM_API_WRAPPER_VERSION,
            "default_version": latest_version,
            "latest_version": latest_version,
            "versions": versions,
            "category": category,
            "category_name": category_name,
            "description": meta.get("description", ""),
        }

    @classmethod
    def get_plugin_reference(cls, plugin_id):
        plugin_source, plugin_code = decode_plugin_id(plugin_id)
        do_not_open = cls._do_not_open_plugin_ids()
        if plugin_id in do_not_open or plugin_code in do_not_open:
            return None

        if plugin_source == PLUGIN_SOURCE_BUILTIN:
            return next((item for item in BuiltinCatalogService.list_plugins() if item["id"] == plugin_id), None)
        if plugin_source != PLUGIN_SOURCE_THIRD_PARTY:
            return None

        plugin_reference = cls._get_third_party_plugin_reference(plugin_code)
        return copy.deepcopy(plugin_reference)

    @staticmethod
    @cached(
        cache=_THIRD_PARTY_REFERENCE_CACHE,
        key=lambda plugin_code: (get_current_tenant_id(), plugin_code),
        lock=_THIRD_PARTY_REFERENCE_CACHE_LOCK,
    )
    def _get_third_party_plugin_reference(plugin_code):
        plugin = next(
            (
                item
                for item in PluginGatewayCatalogService._get_third_party_plugin_entries(search_term=plugin_code)
                if item["code"] == plugin_code
            ),
            None,
        )
        if plugin is None:
            return None
        return PluginGatewayCatalogService._build_third_party_plugin_reference(
            plugin,
            PluginGatewayCatalogService._get_plugin_meta(plugin_code, get_current_tenant_id()),
        )

    @classmethod
    def clear_plugin_reference_cache(cls):
        with cls._THIRD_PARTY_REFERENCE_CACHE_LOCK:
            cls._THIRD_PARTY_REFERENCE_CACHE.clear()

    @classmethod
    def _build_public_api_url(cls, request, view_name, kwargs=None):
        path = reverse(view_name, kwargs=kwargs)
        api_url_template = getattr(settings, "BK_API_URL_TMPL", "")
        stage_name = getattr(settings, "BK_APIGW_STAGE_NAME", "")
        if not api_url_template or not stage_name:
            return request.build_absolute_uri(path)

        api_name = getattr(settings, "BK_APIGW_NAME", "bk-sops")
        base_url = api_url_template.format(api_name=api_name, stage_name=stage_name).rstrip("/")
        if not urlsplit(base_url).path.rstrip("/").endswith("/{}".format(stage_name)):
            base_url = "{}/{}".format(base_url, stage_name)

        if path.startswith(cls.APIGW_BACKEND_PATH_PREFIX + "/"):
            path = path[len(cls.APIGW_BACKEND_PATH_PREFIX) :]
        return "{}{}".format(base_url, path)

    @classmethod
    def _filter_do_not_open_plugins(cls, plugins):
        do_not_open = cls._do_not_open_plugin_ids()
        if not do_not_open:
            return plugins

        filtered_plugins = []
        for plugin in plugins:
            _, plugin_code = decode_plugin_id(plugin["id"])
            if plugin["id"] in do_not_open or plugin_code in do_not_open:
                continue
            filtered_plugins.append(plugin)
        return filtered_plugins

    @staticmethod
    def _do_not_open_plugin_ids():
        plugin_ids = set()
        configs = PluginGatewaySourceConfig.objects.filter(is_enabled=True)
        for config in configs:
            plugin_ids.update(config.do_not_open_list or [])
        return plugin_ids

    @staticmethod
    @cached(
        cache=TTLCache(maxsize=2048, ttl=60),
        key=lambda plugin_code, tenant_id, listing=False: (tenant_id, plugin_code, listing),
        lock=RLock(),
    )
    def _get_plugin_meta(plugin_code, tenant_id, listing=False):
        options = PluginGatewayCatalogService._LIST_REQUEST_OPTIONS if listing else {}
        try:
            plugin_client = (
                PluginServiceApiClient(plugin_code, tenant_id=tenant_id, request_options=options)
                if listing
                else PluginServiceApiClient(plugin_code, tenant_id=tenant_id)
            )
        except PluginServiceException:
            return None

        result = plugin_client.get_meta(**options)
        if not result.get("result"):
            return None
        return result.get("data", {})

    @classmethod
    def _submit_plugin_meta(cls, plugin_code):
        tenant_id = get_current_tenant_id()
        key = (tenant_id, plugin_code)

        # 同一租户的相同插件共享进行中的请求，避免每个分类请求各创建一个线程池。
        def discard(_):
            with cls._META_LOCK:
                cls._PENDING_META.pop(key, None)

        with cls._META_LOCK:
            if key in cls._PENDING_META:
                return cls._PENDING_META[key]
            future = cls._META_EXECUTOR.submit(cls._get_plugin_meta_safely, plugin_code, tenant_id)
            cls._PENDING_META[key] = future
            future.add_done_callback(discard)
            return future

    @classmethod
    def _get_plugin_meta_safely(cls, plugin_code, tenant_id):
        try:
            return cls._get_plugin_meta(plugin_code, tenant_id, listing=True)
        except Exception:
            logger.exception("[plugin_gateway] load third-party plugin meta failed plugin_code=%s", plugin_code)
            return None

    @staticmethod
    @cached(
        cache=TTLCache(maxsize=128, ttl=60),
        key=lambda plugin_code, version: (get_current_tenant_id(), plugin_code, version),
        lock=RLock(),
    )
    def _get_plugin_detail_schema(plugin_code, version):
        try:
            plugin_client = PluginServiceApiClient(plugin_code, tenant_id=get_current_tenant_id())
        except PluginServiceException as e:
            raise PluginGatewaySourceUnavailableError(str(e))

        detail_result = plugin_client.get_detail(version)
        if not detail_result.get("result"):
            raise PluginGatewaySourceUnavailableError(detail_result.get("message", "query plugin detail failed"))
        return detail_result.get("data", {})

    @staticmethod
    def _stringify(value):
        if value is None:
            return ""
        return str(value)
