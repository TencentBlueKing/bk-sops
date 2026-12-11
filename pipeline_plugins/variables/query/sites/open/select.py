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

import requests
from django.conf import settings
from django.http import JsonResponse
from django.urls import re_path
from django.utils.translation import gettext_lazy as _

from gcloud.utils.validate import DomainValidator, outbound_request_options

logger = logging.getLogger("root")


def variable_select_source_data_proxy(request):
    """
    @summary: 获取下拉框源数据的通用接口
    @param request:
    @return:
    """
    url = request.GET.get("url")
    valid_url, allowed_domains = DomainValidator.validate(url)
    if not valid_url:
        return JsonResponse(
            {
                "result": False,
                "message": _("仅允许访问域名({allowed_domains})下的URL").format(
                    allowed_domains=",".join(allowed_domains),
                ),
            }
        )

    try:
        response = requests.get(url=url, timeout=10, **outbound_request_options())
    except Exception as e:
        logger.exception("variable select get data from url[url={url}] raise error: {error}".format(url=url, error=e))
        text = _("请求数据异常: {error}").format(error=e)
        data = [{"text": text, "value": ""}]
        return JsonResponse(data, safe=False)

    # 不跟随重定向：首跳地址已通过域名校验，跳转目标可能不在允许范围内
    if response.is_redirect:
        logger.warning("variable select reject redirect response from url[url={url}]".format(url=url))
        data = [{"text": _("请求地址返回重定向，已拒绝访问，请直接配置最终地址"), "value": ""}]
        return JsonResponse(data, safe=False)

    try:
        data = response.json()
    except Exception:
        try:
            content = response.content.decode(response.encoding)
            logger.exception(
                "variable select get data from url[url={url}] is not a valid JSON: {data}".format(
                    url=url, data=content[:500]
                )
            )
        except Exception:
            logger.exception("variable select get data from url[url={url}] data is not a valid JSON".format(url=url))
        text = _("返回数据格式错误，不是合法 JSON 格式")
        data = [{"text": text, "value": ""}]
        return JsonResponse(data, safe=False)

    # 支持开发者对远程数据源数据配置处理函数，进行再处理
    post_process_function = getattr(settings, "REMOTE_SOURCE_DATA_TRANSFORM_FUNCTION", None)
    if post_process_function and callable(post_process_function):
        try:
            data = post_process_function(data)
        except Exception as e:
            logger.exception(
                "variable select transforming data from remote resource url[url={url}] "
                "raise error: {error}".format(url=url, error=e)
            )
            text = _("远程数据源数据转换失败: {error}").format(error=e)
            data = [{"text": text, "value": ""}]
    return JsonResponse(data, safe=False)


select_urlpatterns = [
    re_path(r"^variable_select_source_data_proxy/$", variable_select_source_data_proxy),
]
