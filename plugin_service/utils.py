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
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from plugin_service import env

MASK_VALUE = "******"
SENSITIVE_KEY_TOKENS = (
    "secret",
    "password",
    "passwd",
    "pwd",
    "token",
    "authorization",
    "cookie",
    "ticket",
    "credential",
    "signature",
    "private_key",
    "access_key",
    "secret_key",
    "api_key",
    "apikey",
    "session_key",
    "sessionid",
    "ssh_key",
    "auth_key",
    "signing_key",
)
SENSITIVE_QUERY_EXACT_KEYS = {"key"}
AUTH_HEADER_PREFIXES = ("bearer ", "basic ", "token ")


def handle_plain_message(message):
    if not isinstance(message, str):
        return message
    if env.PAASV3_APIGW_API_TOKEN:
        message = message.replace(env.PAASV3_APIGW_API_TOKEN, MASK_VALUE)
    if env.PLUGIN_SERVICE_APIGW_APP_SECRET:
        message = message.replace(env.PLUGIN_SERVICE_APIGW_APP_SECRET, MASK_VALUE)
    return message


def is_sensitive_key(key, *, include_exact_query_keys=False):
    if key is None:
        return False
    lowered = str(key).strip().lower()
    if include_exact_query_keys and lowered in SENSITIVE_QUERY_EXACT_KEYS:
        return True
    return any(token in lowered for token in SENSITIVE_KEY_TOKENS)


def mask_url_query(url):
    if not isinstance(url, str) or not url:
        return url
    try:
        parsed = urlsplit(url)
    except ValueError:
        return handle_plain_message(url)

    netloc = parsed.netloc
    if parsed.password is not None:
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = f":{parsed.port}" if parsed.port else ""
        userinfo = f"{parsed.username}:{MASK_VALUE}@" if parsed.username is not None else f":{MASK_VALUE}@"
        netloc = f"{userinfo}{host}{port}"

    query = parsed.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        masked_pairs = [
            (k, MASK_VALUE if is_sensitive_key(k, include_exact_query_keys=True) else handle_plain_message(v))
            for k, v in pairs
        ]
        query = urlencode(masked_pairs, doseq=True)

    return handle_plain_message(urlunsplit((parsed.scheme, netloc, parsed.path, query, parsed.fragment)))


def mask_sensitive_data(value, *, max_depth=8):
    if max_depth <= 0:
        return value
    if isinstance(value, dict):
        return {
            k: MASK_VALUE if is_sensitive_key(k) else mask_sensitive_data(v, max_depth=max_depth - 1)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [mask_sensitive_data(item, max_depth=max_depth - 1) for item in value]
    if isinstance(value, tuple):
        return tuple(mask_sensitive_data(item, max_depth=max_depth - 1) for item in value)
    if isinstance(value, str):
        stripped = value.strip()
        if (stripped.startswith("{") and stripped.endswith("}")) or (
            stripped.startswith("[") and stripped.endswith("]")
        ):
            try:
                parsed = json.loads(value)
            except Exception:
                return handle_plain_message(value)
            if isinstance(parsed, (dict, list)):
                masked = mask_sensitive_data(parsed, max_depth=max_depth - 1)
                return handle_plain_message(json.dumps(masked, ensure_ascii=False))
        return handle_plain_message(value)
    return value


def mask_headers(headers, *, allowlist=None):
    if not isinstance(headers, dict):
        return {}
    normalized_allowlist = {item.lower() for item in allowlist} if allowlist is not None else None
    masked = {}
    for key, val in headers.items():
        key_lower = str(key).lower()
        if normalized_allowlist is not None and key_lower not in normalized_allowlist:
            continue
        if is_sensitive_key(key) or (isinstance(val, str) and val.strip().lower().startswith(AUTH_HEADER_PREFIXES)):
            masked[key] = MASK_VALUE
        else:
            masked[key] = mask_sensitive_data(val)
    return masked


def dump_masked(value, *, max_length=None):
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    masked = mask_sensitive_data(value)
    if isinstance(masked, str):
        text = masked
    else:
        try:
            text = json.dumps(masked, ensure_ascii=False, default=str)
        except Exception:
            text = str(masked)
    text = handle_plain_message(text)
    if max_length is not None and len(text) > max_length:
        return f"{text[:max_length]}...(truncated)"
    return text


def node_execution_id(node_id, version, loop):
    return f"{node_id}:{version}:{loop}"


def output_stream_capability(detail):
    if not isinstance(detail, dict):
        return {}
    capability = detail.get("output_stream")
    return capability if isinstance(capability, dict) else {}
