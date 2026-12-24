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
import os
import time

import requests
from django.core.files.uploadedfile import UploadedFile

from gcloud.core.utils.sites.open.tenant_tools import get_current_tenant_id

from . import env
from .client_decorators import check_use_plugin_service, data_parser, json_response_decoder
from .conf import PLUGIN_CLIENT_LOGGER
from .exceptions import PluginServiceException, PluginServiceNotUse
from .utils import dump_masked, handle_plain_message, mask_headers, mask_url_query

logger = logging.getLogger(PLUGIN_CLIENT_LOGGER)

LOG_HEADER_ALLOWLIST = ("content-type", "x-bk-tenant-id")


class PluginServiceApiClient:
    def __init__(self, plugin_code, plugin_host=None, tenant_id=None, *, request_options=None):
        if not env.USE_PLUGIN_SERVICE == "1":
            raise PluginServiceNotUse("插件服务未启用，请联系管理员进行配置")
        self.plugin_code = plugin_code
        self.tenant_id = tenant_id

        # 如果请求报错，会抛出PluginServiceException类型异常，需要调用方进行捕获处理
        result = PluginServiceApiClient.get_plugin_app_detail(
            plugin_code, tenant_id=tenant_id, **(request_options or {})
        )
        if not result["result"]:
            raise PluginServiceException(result["message"])
        self.plugin_host = plugin_host or os.path.join(result["data"]["url"], "bk_plugin/")
        self.plugin_apigw_name = result["data"]["apigw_name"] or plugin_code

    @classmethod
    def from_apigw(cls, plugin_code, plugin_apigw_name, tenant_id=None):
        if not env.USE_PLUGIN_SERVICE == "1":
            raise PluginServiceNotUse("插件服务未启用，请联系管理员进行配置")
        client = cls.__new__(cls)
        client.plugin_code = plugin_code
        client.tenant_id = tenant_id
        client.plugin_host = ""
        client.plugin_apigw_name = plugin_apigw_name or plugin_code
        return client

    @data_parser
    @json_response_decoder
    def invoke(self, version, data):
        url, headers = self._prepare_apigw_api_request(path_params=["invoke", version], tenant_id=self.tenant_id)

        return requests.post(url, data=json.dumps(data), headers=headers)

    @json_response_decoder
    def dispatch_plugin_api_request(
        self, request_params, inject_headers=None, inject_authorization: dict = None, sensitive_data: dict = None
    ):
        url, headers = self._prepare_apigw_api_request(
            path_params=["plugin_api_dispatch"], inject_authorization=inject_authorization, tenant_id=self.tenant_id
        )
        if inject_headers:
            headers.update(inject_headers)
        # 上传文件的情况
        if any([isinstance(data, UploadedFile) for data in request_params["data"].values()]):
            headers.pop("Content-Type")
            params, files = {}, {}
            for key, value in request_params["data"].items():
                if isinstance(value, UploadedFile):
                    files[key] = (value.name, value.file.read())
                else:
                    params[key] = value
            # form-data 形式不支持嵌套键值对
            request_params.pop("data", None)
            request_params["dumped_data"] = json.dumps(params)
            return PluginServiceApiClient._request_api_and_error_retry(
                url, method="post", data=request_params, headers=headers, files=files
            )
        return PluginServiceApiClient._request_api_and_error_retry(
            url, method="post", data=json.dumps(request_params), headers=headers, sensitive_data=sensitive_data
        )

    @json_response_decoder
    def get_meta(self):
        url = os.path.join(self.plugin_host, "meta")
        headers = self._build_tenant_header()
        return PluginServiceApiClient._request_api_and_error_retry(url, method="get", headers=headers)

    @json_response_decoder
    def get_detail(self, version, **request_options):
        return self.get_detail_response(version, **request_options)

    def get_detail_response(self, version, **request_options):
        url = os.path.join(self.plugin_host, "detail", version)
        headers = self._build_tenant_header()
        return PluginServiceApiClient._request_api_and_error_retry(
            url, method="get", headers=headers, **request_options
        )

    @data_parser
    @json_response_decoder
    def get_schedule(self, trace_id):
        url = os.path.join(self.plugin_host, "schedule", trace_id)
        headers = self._build_tenant_header()
        return PluginServiceApiClient._request_api_and_error_retry(url, method="get", headers=headers)

    def get_execution_output_stream(self, trace_id, node_execution_id, after_sequence=None):
        path_params = ["bk_plugin", "stream", trace_id]
        return self._request_execution_preview(
            path_params, node_execution_id, stream=True, after_sequence=after_sequence
        )

    def get_execution_reasoning(self, trace_id, node_execution_id):
        path_params = ["bk_plugin", "openapi", "agent", "execution", trace_id, "reasoning", ""]
        return self._request_execution_preview(path_params, node_execution_id, stream=False)

    def _request_execution_preview(self, path_params, node_execution_id, *, stream, after_sequence=None):
        """返回原始响应，由调用方负责关闭。"""
        url, headers = self._prepare_apigw_api_request(path_params=path_params, tenant_id=self.tenant_id)
        headers["Accept"] = "text/event-stream" if stream else "application/json"
        params = {"node_execution_id": node_execution_id}
        if stream and after_sequence:
            params["after_sequence"] = str(after_sequence)
            headers["Last-Event-ID"] = str(after_sequence)
        return requests.get(
            url,
            headers=headers,
            params=params,
            stream=stream,
            timeout=(5, 60 if stream else 5),
            allow_redirects=False,
        )

    def _build_tenant_header(self):
        if self.tenant_id:
            return {"X-Bk-Tenant-Id": self.tenant_id}
        return {}

    @staticmethod
    @check_use_plugin_service
    def get_plugin_logs(plugin_code, trace_id, scroll_id=None, tenant_id=None):
        result = PluginServiceApiClient.get_paas_logs(
            plugin_code, trace_id, scroll_id, environment="prod", tenant_id=tenant_id
        )
        if result.get("result") is False:
            return result
        return {"result": True, "message": None, "data": result}

    @staticmethod
    def get_plugin_list(search_term=None, limit=100, offset=0, distributor_code_name=None, tenant_id=None, **kwargs):
        """获取插件服务列表"""
        if not env.USE_PLUGIN_SERVICE == "1":
            return {
                "result": True,
                "message": "插件服务未启用，请联系管理员进行配置",
                "data": {"count": 0, "plugins": []},
            }
        result = PluginServiceApiClient.get_paas_plugin_info(
            search_term=search_term,
            environment="prod",
            limit=limit,
            offset=offset,
            distributor_code_name=distributor_code_name,
            tenant_id=tenant_id,
            **kwargs,
        )
        if result.get("result") is False:
            return result

        plugins = [
            {
                "code": plugin["code"],
                "name": plugin["name"],
                "logo_url": plugin["logo_url"],
                "creator": plugin["creator"],
                "tag_info": plugin.get("tag_info"),
            }
            for plugin in result["results"]
        ]
        count = result["count"]

        return {"result": True, "message": None, "data": {"count": count, "plugins": plugins}}

    @staticmethod
    def get_plugin_tags_list(tenant_id=None, **kwargs):
        """获取插件tag列表"""
        if not env.USE_PLUGIN_SERVICE == "1":
            return {"result": True, "message": "插件服务未启用，请联系管理员进行配置", "data": None}
        result = PluginServiceApiClient.get_paas_plugin_tags(environment="prod", tenant_id=tenant_id, **kwargs)
        if isinstance(result, dict) and result.get("result") is False:
            return result
        return {"result": True, "message": None, "data": result}

    @staticmethod
    def get_plugin_detail_list(search_term=None, tenant_id=None, **kwargs):
        """获取插件服务列表及详情信息"""
        if not env.USE_PLUGIN_SERVICE == "1":
            return {
                "result": True,
                "message": "插件服务未启用，请联系管理员进行配置",
                "data": {"count": 0, "plugins": []},
            }
        result = PluginServiceApiClient.batch_get_paas_plugin_detailed_info(
            search_term=search_term, environment="prod", tenant_id=tenant_id, **kwargs
        )
        if result.get("result") is False:
            return result
        return {"result": True, "message": None, "data": {"count": result["count"], "plugins": result["results"]}}

    @staticmethod
    @check_use_plugin_service
    def get_plugin_app_detail(plugin_code, tenant_id=None, **request_options):
        options = {"request_options": request_options} if request_options else {}
        result = PluginServiceApiClient.get_paas_plugin_info(
            plugin_code, environment="prod", tenant_id=tenant_id, **options
        )

        if result.get("result") is False:
            return {
                "result": False,
                "data": None,
                "message": f"Plugin Service {plugin_code} network error: {result.get('message')}",
            }

        info = result["deployed_statuses"][env.APIGW_ENVIRONMENT]
        if not info["deployed"]:
            return {"result": False, "data": None, "message": f"Plugin Service {plugin_code} does not deployed."}
        plugin = result["plugin"]
        profile = result["profile"]

        default_host = ""
        hosts = []
        DEFAULT_HOST_TYPE = 2
        for address in info["addresses"]:
            if address["type"] == DEFAULT_HOST_TYPE:
                default_host = address["address"]
            hosts.append(address["address"])

        return {
            "result": True,
            "message": None,
            "data": {
                "url": default_host,
                "urls": hosts,
                "name": plugin["name"],
                "code": plugin["code"],
                "updated": plugin["updated"],
                "apigw_name": profile["api_gw_name"],
                "tag_info": plugin.get("tag_info"),
            },
        }

    @staticmethod
    @json_response_decoder
    def get_paas_plugin_info(
        plugin_code=None,
        environment=None,
        limit=100,
        offset=0,
        search_term=None,
        distributor_code_name=None,
        tenant_id=None,
        *,
        request_options=None,
        **kwargs,
    ):
        """可支持通过PaaS平台请求获取插件服务列表或插件详情"""
        url, headers = PluginServiceApiClient._prepare_paas_api_request(
            path_params=["system/bk_plugins", plugin_code if plugin_code else ""],
            environment=environment,
            tenant_id=tenant_id,
        )
        params = {}
        if not plugin_code:
            # list接口相关参数
            params.update({"limit": limit, "offset": offset, "has_deployed": True})
            if search_term:
                params.update({"search_term": search_term})
            if distributor_code_name:
                params.update({"distributor_code_name": distributor_code_name})
        return PluginServiceApiClient._request_api_and_error_retry(
            url, method="get", params={**params, **kwargs}, headers=headers, **(request_options or {})
        )

    @staticmethod
    @json_response_decoder
    def batch_get_paas_plugin_detailed_info(
        environment=None, search_term=None, distributor_code_name=None, tenant_id=None, **kwargs
    ):
        """通过PaaS平台批量请求插件服务列表及对应详情"""
        url, headers = PluginServiceApiClient._prepare_paas_api_request(
            path_params=["system/bk_plugins/batch/detailed"], environment=environment, tenant_id=tenant_id
        )
        params = {"has_deployed": True, **kwargs}
        if search_term:
            params.update({"search_term": search_term})
        if distributor_code_name:
            params.update({"distributor_code_name": distributor_code_name})
        return PluginServiceApiClient._request_api_and_error_retry(url, method="get", params=params, headers=headers)

    @staticmethod
    @json_response_decoder
    def get_paas_logs(plugin_code, trace_id, scroll_id=None, environment=None, tenant_id=None):
        """通过PaaS平台查询插件服务日志"""
        url, headers = PluginServiceApiClient._prepare_paas_api_request(
            path_params=["system/bk_plugins", plugin_code, "logs"], environment=environment, tenant_id=tenant_id
        )
        headers.update({"Content-Type": "application/json"})

        data = {"trace_id": trace_id}
        if scroll_id:
            data.update({"scroll_id": scroll_id})

        return PluginServiceApiClient._request_api_and_error_retry(
            url, method="post", data=json.dumps(data), headers=headers
        )

    @staticmethod
    @json_response_decoder
    def get_paas_plugin_tags(environment=None, tenant_id=None, **kwargs):
        """通过PaaS获取插件分类列表"""
        url, headers = PluginServiceApiClient._prepare_paas_api_request(
            path_params=["system/bk_plugin_tags"], environment=environment, tenant_id=tenant_id
        )
        return PluginServiceApiClient._request_api_and_error_retry(url, method="get", headers=headers)

    def _prepare_apigw_api_request(self, path_params: list, inject_authorization: dict = None, tenant_id=None):
        """插件服务APIGW接口请求信息准备"""
        try:
            base_url = env.PLUGIN_APIGW_API_HOST_FORMAT.format(self.plugin_apigw_name)
        except KeyError:
            base_url = env.PLUGIN_APIGW_API_HOST_FORMAT.format(api_name=self.plugin_apigw_name)
        url = os.path.join(base_url, env.APIGW_ENVIRONMENT, *path_params)
        authorization_info = {
            "bk_app_code": env.PLUGIN_SERVICE_APIGW_APP_CODE,
            "bk_app_secret": env.PLUGIN_SERVICE_APIGW_APP_SECRET,
        }

        if inject_authorization:
            authorization_info.update(inject_authorization)

        headers = {
            "X-Bkapi-Authorization": json.dumps(authorization_info),
            "X-Bk-Tenant-Id": get_current_tenant_id(),
            "Content-Type": "application/json",
        }
        if tenant_id:
            headers["X-Bk-Tenant-Id"] = tenant_id
        return url, headers

    @staticmethod
    def _prepare_paas_api_request(path_params: list, environment=None, tenant_id=None):
        """PaaS平台服务接口请求信息准备"""
        url = os.path.join(
            env.PAASV3_APIGW_API_HOST or f"{env.APIGW_NETWORK_PROTOCAL}://paasv3.{env.APIGW_URL_SUFFIX}",
            environment or env.APIGW_ENVIRONMENT,
            *path_params,
        )

        authorization_info = {
            "bk_app_code": env.PLUGIN_SERVICE_APIGW_APP_CODE,
            "bk_app_secret": env.PLUGIN_SERVICE_APIGW_APP_SECRET,
        }

        headers = {
            "X-Bkapi-Authorization": json.dumps(authorization_info),
            "X-Bk-Tenant-Id": get_current_tenant_id(),
        }

        if tenant_id:
            headers["X-Bk-Tenant-Id"] = tenant_id

        if env.PAASV3_APIGW_API_TOKEN:
            headers.update({"Authorization": "Bearer {}".format(env.PAASV3_APIGW_API_TOKEN)})

        return url, headers

    @staticmethod
    def _build_masked_log_context(kwargs, sensitive_data=None):
        log_kwargs = {}
        headers = kwargs.get("headers")
        if headers is not None:
            log_kwargs["headers"] = mask_headers(headers, allowlist=LOG_HEADER_ALLOWLIST)

        if "params" in kwargs and kwargs["params"] is not None:
            log_kwargs["params"] = dump_masked(kwargs["params"])

        raw_data = kwargs.get("data")
        if raw_data is not None:
            data_for_log = copy.deepcopy(raw_data)
            if sensitive_data:
                if isinstance(data_for_log, str):
                    try:
                        data_dict = json.loads(data_for_log)
                    except Exception:
                        data_dict = None
                else:
                    data_dict = data_for_log

                if isinstance(data_dict, dict) and "data" in data_dict:
                    data_dict["data"] = sensitive_data
                    data_for_log = json.dumps(data_dict) if isinstance(raw_data, str) else data_dict
            log_kwargs["data"] = dump_masked(data_for_log)

        if "json" in kwargs and kwargs["json"] is not None:
            log_kwargs["json"] = dump_masked(kwargs["json"])

        if "files" in kwargs and isinstance(kwargs["files"], dict):
            log_kwargs["files"] = {
                k: v[0] if isinstance(v, tuple) and v else "<file>" for k, v in kwargs["files"].items()
            }

        return log_kwargs

    @staticmethod
    def _request_api_and_error_retry(url, method, *, retry=True, **kwargs):
        """请求API接口,失败进行重试"""
        # 从 kwargs 中取出 sensitive_data（用于日志掩码，不发送给插件服务）
        sensitive_data = kwargs.pop("sensitive_data", None)
        masked_url = mask_url_query(url)
        log_context = PluginServiceApiClient._build_masked_log_context(kwargs, sensitive_data=sensitive_data)

        if not retry:
            start_time = time.monotonic()
            try:
                result = getattr(requests, method)(url, **kwargs)
                duration_ms = int((time.monotonic() - start_time) * 1000)
                logger.info(
                    "[PluginServiceApiClient] method=%s url=%s status=%s duration_ms=%s invoke_num=%s context=%s",
                    method,
                    masked_url,
                    result.status_code,
                    duration_ms,
                    1,
                    log_context,
                )
                return result
            except Exception as e:
                duration_ms = int((time.monotonic() - start_time) * 1000)
                logger.error(
                    "[PluginServiceApiClient] request api error, method=%s url=%s status=%s duration_ms=%s "
                    "invoke_num=%s error=%s context=%s",
                    method,
                    masked_url,
                    None,
                    duration_ms,
                    1,
                    handle_plain_message(str(e)),
                    log_context,
                )
                raise

        result = None
        last_error = None
        max_attempts = max(1, int(env.BKAPP_INVOKE_PAAS_RETRY_NUM))
        for invoke_num in range(1, max_attempts + 1):
            start_time = time.monotonic()
            result = None
            try:
                result = getattr(requests, method)(url, **kwargs)
                duration_ms = int((time.monotonic() - start_time) * 1000)
                logger.info(
                    "[PluginServiceApiClient] method=%s url=%s status=%s duration_ms=%s invoke_num=%s context=%s",
                    method,
                    masked_url,
                    result.status_code,
                    duration_ms,
                    invoke_num,
                    log_context,
                )
                result.raise_for_status()
                return result
            except Exception as e:
                last_error = e
                duration_ms = int((time.monotonic() - start_time) * 1000)
                status_code = getattr(result, "status_code", None)
                logger.error(
                    "[PluginServiceApiClient] request api error, method=%s url=%s status=%s duration_ms=%s "
                    "invoke_num=%s error=%s context=%s",
                    method,
                    masked_url,
                    status_code,
                    duration_ms,
                    invoke_num,
                    handle_plain_message(str(e)),
                    log_context,
                )

        if result is not None:
            return result
        if last_error is not None:
            raise last_error
        raise RuntimeError(f"request failed without response: {method} {masked_url}")
