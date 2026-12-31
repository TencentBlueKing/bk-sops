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
import traceback

import ujson as json
from django.conf import settings
from django.utils.translation import gettext_lazy as _

from gcloud.core.utils.sites.open.tenant_tools import get_current_tenant_id
from gcloud.iam_auth import get_iam_client
from gcloud.iam_auth.constants import HTTP_AUTH_FORBIDDEN_CODE

logger = logging.getLogger("root")


def _api_result_error_text(result):
    """优先使用 message，配置平台等组件把错误放在 bk_error_msg。"""

    return result.get("message") or result.get("bk_error_msg") or ""


def handle_api_error(system, api_name, params, result, tenant_id=None):
    request_id = result.get("request_id", "")
    error_text = _api_result_error_text(result)
    error_code = result.get("code", result.get("bk_error_code"))
    tenant_id = tenant_id or get_current_tenant_id()
    iam = get_iam_client(tenant_id)
    if error_code == HTTP_AUTH_FORBIDDEN_CODE:
        permission = result.get("permission", {})

        if not permission:
            message = _(
                "调用{system}接口{api_name}无权限，返回数据中 permission 为空，请联系第三方平台开发者\ndetails: {result}".format(
                    system=system, api_name=api_name, result=result
                )
            )

        else:
            try:
                apply_result, apply_message, url = iam.get_apply_url(permission)
            except Exception:
                apply_result = False
                apply_message = traceback.format_exc()
                url = None

            if apply_result:
                message = _("调用{system}接口{api_name}无权限：<a href='{url}' target='_blank'>申请权限</a>。").format(
                    system=system, api_name=api_name, url=url
                )
                message = "{prefix}\n details: error={error}, params={params}".format(
                    prefix=message, params=json.dumps(params), error=error_text
                )
                if request_id:
                    message = "{}, request_id={}".format(message, request_id)
            else:
                message = _(
                    "调用{system}接口{api_name}无权限，获取申请权限接口失败\nerror={error}\ndetails: {result}\n".format(
                        system=system, api_name=api_name, result=result, error=apply_message
                    )
                )

    else:
        message = _("调用{system}接口{api_name}返回失败, error={error}, params={params}").format(
            system=system, api_name=api_name, error=error_text, params=json.dumps(params)
        )
        if request_id:
            message = "{}, request_id={}".format(message, request_id)

    logger.error(message)

    handle_plain_log(message)
    return message


def handle_plain_log(plain_log):
    if plain_log:
        for key_word in settings.LOG_SHIELDING_KEYWORDS:
            plain_log = plain_log.replace(key_word, "******")
    return plain_log
