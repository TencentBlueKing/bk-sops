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
import hmac
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import ujson as json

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
        return url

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
        masked_pairs = [(k, MASK_VALUE if is_sensitive_key(k, include_exact_query_keys=True) else v) for k, v in pairs]
        query = urlencode(masked_pairs, doseq=True)

    return urlunsplit((parsed.scheme, netloc, parsed.path, query, parsed.fragment))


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
                return value
            if isinstance(parsed, (dict, list)):
                masked = mask_sensitive_data(parsed, max_depth=max_depth - 1)
                return json.dumps(masked, ensure_ascii=False)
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
            text = json.dumps(masked, ensure_ascii=False)
        except Exception:
            text = str(masked)
    if max_length is not None and len(text) > max_length:
        return f"{text[:max_length]}...(truncated)"
    return text


def get_signature(method, path, app_secret, params=None, data=None):
    """generate signature"""
    kwargs = {}
    if params:
        kwargs.update(params)
    if data:
        data = json.dumps(data) if isinstance(data, dict) else data
        kwargs["data"] = data
    kwargs = "&".join(["%s=%s" % (k, v) for k, v in sorted(list(kwargs.items()), key=lambda x: x[0])])
    orignal = "%s%s?%s" % (method, path, kwargs)
    signature = base64.b64encode(hmac.new(str(app_secret), orignal, hashlib.sha256).digest())
    return signature
