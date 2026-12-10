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
import json
import re

from plugin_service import env

MASK_TEXT = "******"

# 按字段名判定敏感字段：凭据类字段的“名字”是稳定的，值会随用户/应用变化，
# 因此按名字掩码不会因为换了 token 或新增凭据而失效（按值替换会）。
SENSITIVE_KEY_PATTERN = re.compile(
    r"(token|ticket|password|passwd|secret|authorization|cookie|csrf|private_key)",
    re.IGNORECASE,
)

# headers 走白名单：只有明确无敏感含义的头才原样输出，其余一律整字段掩码。
LOG_SAFE_HEADERS = frozenset({"content-type", "x-bk-tenant-id"})

MAX_LOG_FIELD_LENGTH = 2000


def handle_plain_message(message):
    if env.PAASV3_APIGW_API_TOKEN:
        message = message.replace(env.PAASV3_APIGW_API_TOKEN, MASK_TEXT)
    return message.replace(env.PLUGIN_SERVICE_APIGW_APP_SECRET, MASK_TEXT)


def mask_sensitive_data(value):
    """按字段名递归掩码，返回新的结构，不修改入参。

    掩码规则命中字段名即整值替换：凭据可以出现在任意层级（headers、body、
    子流程参数、子流程的出参），逐层替换才能覆盖嵌套结构。
    """
    if isinstance(value, dict):
        masked = {}
        for key, item in value.items():
            if isinstance(key, str) and SENSITIVE_KEY_PATTERN.search(key) and item not in (None, ""):
                masked[key] = MASK_TEXT
            else:
                masked[key] = mask_sensitive_data(item)
        return masked
    if isinstance(value, (list, tuple)):
        return [mask_sensitive_data(item) for item in value]
    return value


def mask_headers(headers):
    """headers 只有白名单内的字段原样输出，其余整字段掩码。"""
    masked = {}
    for key, value in (headers or {}).items():
        if isinstance(key, str) and key.lower() in LOG_SAFE_HEADERS:
            masked[key] = value
        else:
            masked[key] = MASK_TEXT
    return masked


def dump_masked(value, max_length=MAX_LOG_FIELD_LENGTH):
    """把已掩码的结构序列化成单行字符串，超长截断。

    单行是硬性要求：同一 message 还会被纯文本 handler（pipeline_engine_context /
    bamboo_engine_context）消费，多行会把一条日志拆成多条。
    """
    text = json.dumps(mask_sensitive_data(value), ensure_ascii=False, default=str)
    if len(text) > max_length:
        text = "{}(truncated, length={})".format(text[:max_length], len(text))
    return text


def node_execution_id(node_id, version, loop):
    return f"{node_id}:{version}:{loop}"


def output_stream_capability(detail):
    if not isinstance(detail, dict):
        return {}
    capability = detail.get("output_stream")
    return capability if isinstance(capability, dict) else {}
