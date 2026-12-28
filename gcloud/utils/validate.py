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
import ipaddress
import logging
import socket
import threading
from abc import ABCMeta, abstractmethod
from contextlib import contextmanager
from urllib.parse import urljoin, urlparse

import requests
import tldextract
import ujson as json
from django.conf import settings
from django.utils.translation import gettext_lazy as _
from requests.adapters import HTTPAdapter

logger = logging.getLogger("root")

HTTP_PLUGIN_ALLOWED_SCHEMES = {"http", "https"}
REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}
UNSAFE_IP_ATTRS = ("is_private", "is_loopback", "is_link_local", "is_multicast", "is_reserved", "is_unspecified")
# 允许内网地址时仍然拒绝本机、链路本地（含云厂商元数据地址）等目标
ALWAYS_UNSAFE_IP_ATTRS = ("is_loopback", "is_link_local", "is_multicast", "is_reserved", "is_unspecified")
CROSS_ORIGIN_STRIP_HEADERS = {"authorization", "proxy-authorization", "cookie", "host"}
REDIRECT_DROP_BODY_HEADERS = {"content-length", "content-type", "transfer-encoding"}

_resolved_ips_local = threading.local()


@contextmanager
def _capture_resolved_ips():
    stack = getattr(_resolved_ips_local, "stack", None)
    if stack is None:
        stack = []
        _resolved_ips_local.stack = stack
    captured = {}
    stack.append(captured)
    try:
        yield captured
    finally:
        stack.pop()


def _record_resolved_ips(hostname, ips):
    stack = getattr(_resolved_ips_local, "stack", None)
    if stack:
        stack[-1][hostname] = list(ips)


def get_top_level_domain(url):
    # 提取域名部分
    extracted = tldextract.extract(url)
    # 拼合主域名和顶级域名，形成一级域名
    top_level_domain = "{}.{}".format(extracted.domain, extracted.suffix)
    return top_level_domain


def normalize_domain(domain):
    if not domain:
        return ""
    parsed = urlparse(domain if "://" in domain else "//{}".format(domain))
    try:
        hostname = parsed.hostname or domain
    except ValueError:
        hostname = domain
    return hostname.strip().strip(".").lower()


def get_url_hostname(url):
    if not isinstance(url, str) or not url:
        return None
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
    except ValueError:
        return None
    if parsed.scheme not in HTTP_PLUGIN_ALLOWED_SCHEMES or not parsed.netloc or not hostname:
        return None
    return hostname.strip().strip(".").lower()


def host_match_allowed_domains(hostname, allowed_domains):
    for allowed_domain in allowed_domains:
        allowed_domain = normalize_domain(allowed_domain)
        if not allowed_domain:
            continue

        if allowed_domain.startswith("*."):
            suffix = allowed_domain[2:]
            if hostname.endswith(".{}".format(suffix)):
                return True
            continue

        if hostname == allowed_domain or hostname.endswith(".{}".format(allowed_domain)):
            return True

    return False


def is_safe_ip_address(ip, allow_private=False):
    if getattr(ip, "ipv4_mapped", None):
        return is_safe_ip_address(ip.ipv4_mapped, allow_private)

    unsafe_attrs = ALWAYS_UNSAFE_IP_ATTRS if allow_private else UNSAFE_IP_ATTRS
    for attr in unsafe_attrs:
        if getattr(ip, attr):
            return False
    return True


def parse_ip_address(hostname):
    try:
        return ipaddress.ip_address(hostname)
    except ValueError:
        return None


def resolve_host_ips(hostname, *, raise_on_dns_error=False):
    try:
        address_infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except OSError:
        if raise_on_dns_error:
            raise
        logger.warning("resolve outbound domain failed: %s", hostname)
        return []

    ips = []
    seen = set()
    for address_info in address_infos:
        ip = address_info[4][0].split("%", 1)[0]
        try:
            parsed_ip = ipaddress.ip_address(ip)
        except ValueError:
            logger.warning("ignore invalid resolved ip: %s", ip)
            continue
        if parsed_ip not in seen:
            seen.add(parsed_ip)
            ips.append(parsed_ip)

    return ips


def host_resolves_to_safe_ips(hostname, allow_private=False, *, raise_on_dns_error=False):
    ip = parse_ip_address(hostname)
    if ip:
        if is_safe_ip_address(ip, allow_private):
            _record_resolved_ips(hostname, [ip])
            return True
        return False

    ips = resolve_host_ips(hostname, raise_on_dns_error=raise_on_dns_error)
    if not ips:
        return False

    if all(is_safe_ip_address(ip, allow_private) for ip in ips):
        _record_resolved_ips(hostname, ips)
        return True
    return False


def split_domains(domains):
    if not domains:
        return []
    if isinstance(domains, str):
        domains = domains.split(",")
    return [normalize_domain(domain) for domain in domains if domain and domain.strip()]


def validate_url_with_domains(url, allowed_domains, allow_private=False, *, raise_on_dns_error=False):
    hostname = get_url_hostname(url)
    if not hostname:
        return False, allowed_domains

    if not host_match_allowed_domains(hostname, allowed_domains):
        return False, allowed_domains

    if not host_resolves_to_safe_ips(hostname, allow_private, raise_on_dns_error=raise_on_dns_error):
        return False, allowed_domains

    return True, []


class RequestValidator(object, metaclass=ABCMeta):
    @abstractmethod
    def validate(self, request, *args, **kwargs):
        """
        return is_valid(bool), err(str)
        """
        raise NotImplementedError()


class ObjectJsonBodyValidator(RequestValidator):
    def validate(self, request, *args, **kwargs):

        try:
            data = json.loads(request.body)
        except Exception:
            message = _("非法请求: 数据错误, 请求不是合法的Json格式 | validate")
            logger.error(message)
            return False, message

        if not isinstance(data, dict):
            return False, "request body must be a object"

        self.data = data

        return True, ""


class DomainValidator(object):
    """域名校验."""

    @staticmethod
    def validate(url):
        """
        return is_valid(bool), err(str)
        """
        if not settings.ENABLE_HTTP_PLUGIN_DOMAINS_CHECK:
            return True, []

        allowed_domains = []
        if not settings.ALLOWED_HTTP_PLUGIN_DOMAINS:
            # 默认只允许访问蓝鲸域名
            allowed_domains = [get_top_level_domain(settings.BK_URL)]
        else:
            allowed_domains = [normalize_domain(domain) for domain in settings.ALLOWED_HTTP_PLUGIN_DOMAINS.split(",")]

        return validate_url_with_domains(url, allowed_domains)


class OutboundCallbackValidator(object):
    """任务回调、模板 webhook、AI 群通知等由服务端主动发出的请求地址校验。

    与 HTTP 插件白名单分开配置，避免为了放行回调地址而放宽插件可访问的范围。
    """

    @staticmethod
    def validate(url, extra_allowed_domains=None, *, raise_on_dns_error=False):
        """
        return is_valid(bool), allowed_domains(list)
        """
        if not getattr(settings, "ENABLE_OUTBOUND_CALLBACK_DOMAINS_CHECK", True):
            return True, []

        allowed_domains = split_domains(getattr(settings, "ALLOWED_OUTBOUND_CALLBACK_DOMAINS", ""))
        if not allowed_domains:
            # 未配置时只允许访问蓝鲸域名
            allowed_domains = [get_top_level_domain(settings.BK_URL)]
        allowed_domains.extend(split_domains(extra_allowed_domains))

        return validate_url_with_domains(
            url,
            allowed_domains,
            allow_private=getattr(settings, "ALLOW_OUTBOUND_CALLBACK_PRIVATE_IP", False),
            raise_on_dns_error=raise_on_dns_error,
        )

    @classmethod
    def is_valid_task_callback(cls, url):
        """建单时可省略完成回调。指定地址时，建单和发送都需按当时的解析结果校验。"""
        if url is None or url == "":
            return True
        if not isinstance(url, str):
            return False
        try:
            parsed = urlparse(url)
            if parsed.scheme not in HTTP_PLUGIN_ALLOWED_SCHEMES or not parsed.hostname or parsed.username is not None:
                return False
            if parsed.port == 0:
                return False
        except ValueError:
            return False
        valid, _ = cls.validate(url)
        return valid

    @classmethod
    def validate_ai_notify_webhook(cls, url):
        return cls.validate(url, extra_allowed_domains=getattr(settings, "ALLOWED_AI_NOTIFY_WEBHOOK_DOMAINS", ""))


class OutboundRequestValidationError(requests.RequestException):
    """出站请求目标地址未通过校验时抛出的异常。"""

    def __init__(self, url, allowed_domains=None, message="outbound url is not allowed"):
        self.url = url
        self.allowed_domains = list(allowed_domains or [])
        super().__init__(message)


def _build_host_header(parsed):
    hostname = parsed.hostname
    if not hostname:
        return ""
    host = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
    try:
        port = parsed.port
    except ValueError:
        port = None
    default_port = 443 if parsed.scheme == "https" else 80
    if port and port != default_port:
        return f"{host}:{port}"
    return host


def _get_url_origin(url):
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    hostname = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is None:
        port = 443 if scheme == "https" else 80
    return scheme, hostname, port


def _drop_headers_case_insensitive(headers, names_to_drop):
    return {k: v for k, v in headers.items() if k.lower() not in names_to_drop}


def _select_pinned_ip(ips):
    if not getattr(settings, "ENABLE_IPV6", False):
        for ip in ips:
            if ip.version == 4:
                return str(ip)
    return str(ips[0])


class PinnedAddressHTTPAdapter(HTTPAdapter):
    """固定连接已校验解析地址的 HTTPAdapter，同时保留原始 Host 请求头和 TLS SNI 主机名。"""

    def __init__(self, resolved_ip, original_hostname, *args, **kwargs):
        self.resolved_ip = str(resolved_ip)
        self.original_hostname = original_hostname
        super().__init__(*args, **kwargs)

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        host_params, pool_kwargs = super().build_connection_pool_key_attributes(request, verify, cert=cert)
        host_params["host"] = self.resolved_ip
        if host_params.get("scheme") == "https":
            pool_kwargs["server_hostname"] = self.original_hostname
            pool_kwargs["assert_hostname"] = self.original_hostname
        return host_params, pool_kwargs

    def add_headers(self, request, **kwargs):
        super().add_headers(request, **kwargs)
        if "Host" not in request.headers:
            host_header = _build_host_header(urlparse(request.url))
            if host_header:
                request.headers["Host"] = host_header


def _run_validator(validator, url):
    result = validator(url)
    if isinstance(result, tuple):
        return bool(result[0]), list(result[1] or [])
    return bool(result), []


def _close_response(response):
    if getattr(response, "raw", None) is not None:
        response.close()


def safe_outbound_request(method, url, validator, *, max_redirects=0, verify=True, **kwargs):
    """统一执行连接前地址校验、固定连接已校验的解析地址以及逐跳重定向校验。"""
    max_redirects = max(0, int(max_redirects or 0))
    request_kwargs = dict(kwargs)
    request_kwargs.pop("allow_redirects", None)
    current_headers = dict(request_kwargs.pop("headers", None) or {})
    current_method = method
    current_url = url
    stream = bool(request_kwargs.get("stream", False))

    for hop in range(max_redirects + 1):
        with _capture_resolved_ips() as captured:
            valid, allowed_domains = _run_validator(validator, current_url)
        if not valid:
            raise OutboundRequestValidationError(current_url, allowed_domains=allowed_domains)

        parsed = urlparse(current_url)
        hostname = get_url_hostname(current_url)
        resolved_ips = captured.get(hostname) if hostname else None

        session = requests.Session()
        if "proxies" not in request_kwargs:
            session.trust_env = False
        if resolved_ips and parsed.scheme in HTTP_PLUGIN_ALLOWED_SCHEMES:
            pinned_ip = _select_pinned_ip(resolved_ips)
            adapter = PinnedAddressHTTPAdapter(resolved_ip=pinned_ip, original_hostname=hostname)
            session.mount(f"{parsed.scheme}://", adapter)

        try:
            response = session.request(
                method=current_method,
                url=current_url,
                headers=current_headers,
                verify=verify,
                allow_redirects=False,
                **request_kwargs,
            )
        except Exception:
            session.close()
            raise

        if max_redirects == 0:
            if not stream:
                session.close()
            return response

        location = response.headers.get("Location")
        if response.status_code in REDIRECT_STATUS_CODES and location:
            if hop >= max_redirects:
                _close_response(response)
                session.close()
                raise requests.TooManyRedirects(f"Exceeded {max_redirects} redirects", response=response)

            next_url = urljoin(current_url, location.strip())
            status_code = response.status_code
            _close_response(response)
            session.close()

            request_kwargs.pop("params", None)
            if status_code == 303 or (status_code in (301, 302) and current_method.upper() == "POST"):
                current_method = "GET"
                request_kwargs.pop("data", None)
                request_kwargs.pop("json", None)
                request_kwargs.pop("files", None)
                current_headers = _drop_headers_case_insensitive(current_headers, REDIRECT_DROP_BODY_HEADERS)

            if _get_url_origin(current_url) != _get_url_origin(next_url):
                current_headers = _drop_headers_case_insensitive(current_headers, CROSS_ORIGIN_STRIP_HEADERS)

            current_url = next_url
            continue

        if not stream:
            session.close()
        return response

    raise requests.TooManyRedirects(f"Exceeded {max_redirects} redirects")
