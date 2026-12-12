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

import os

from django.conf import settings

USE_PLUGIN_SERVICE = os.getenv("BKAPP_USE_PLUGIN_SERVICE", False)

PLUGIN_SERVICE_APIGW_APP_CODE = os.getenv("BKAPP_PLUGIN_SERVICE_APIGW_APP_CODE", settings.APP_CODE)
PLUGIN_SERVICE_APIGW_APP_SECRET = os.getenv("BKAPP_PLUGIN_SERVICE_APIGW_APP_SECRET", settings.APP_TOKEN)

PAASV3_APIGW_API_TOKEN = os.getenv("BKAPP_PAASV3_APIGW_API_TOKEN")
APIGW_ENVIRONMENT = os.getenv("BKAPP_APIGW_ENVIRONMENT", settings.ENVIRONMENT)
APIGW_NETWORK_PROTOCAL = os.getenv("BKAPP_APIGW_NETWORK_PROTOCAL", "http")
APIGW_URL_SUFFIX = os.getenv("BKAPP_APIGW_URL_SUFFIX")
PAASV3_APIGW_API_HOST = os.getenv("BKAPP_PAASV3_APIGW_API_HOST")
PLUGIN_APIGW_API_HOST_FORMAT = os.getenv(
    "BKAPP_PLUGIN_APIGW_API_HOST_FORMAT", f"{APIGW_NETWORK_PROTOCAL}://{{}}.{APIGW_URL_SUFFIX}"
)

# 节点详情中的实时输出和思考过程，默认关闭。兼容已有环境变量。
ENABLE_NODE_EXECUTION_PREVIEW = (
    os.getenv("BKAPP_ENABLE_NODE_EXECUTION_PREVIEW", os.getenv("BKAPP_ENABLE_NODE_ANSWER_STREAM", "0")) == "1"
)

BKAPP_INVOKE_PAAS_RETRY_NUM = int(os.getenv("BKAPP_REQUEST_PAAS_RETRY_NUM", 3))

APIGW_USER_AUTH_KEY_NAME = os.getenv("BKAPP_APIGW_USER_AUTH_KEY_NAME", "bk_token")

OUTPUT_STREAM_PROTOCOL = "agui-sse-v1"

# 第三方插件表单渲染模式：
# - declarative_only: 默认模式，始终清空 renderform，统一由前端基于声明式 inputs 渲染
# - allowlist: 仅白名单内的插件保留自定义 renderform，其余插件清空 renderform 由前端基于声明式 inputs 渲染
# - compat: 兼容模式，保留全部插件返回的 renderform
PLUGIN_SERVICE_RENDERFORM_MODE = os.getenv("BKAPP_PLUGIN_SERVICE_RENDERFORM_MODE", "declarative_only").strip().lower()

# 允许保留自定义 renderform 的第三方插件编码白名单（逗号分隔）
PLUGIN_SERVICE_RENDERFORM_ALLOWLIST = frozenset(
    code.strip() for code in os.getenv("BKAPP_PLUGIN_SERVICE_RENDERFORM_ALLOWLIST", "").split(",") if code.strip()
)
