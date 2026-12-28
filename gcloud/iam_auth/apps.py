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

from django.apps import AppConfig
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from gcloud.iam_auth.domains import build_iam_v4_api_url, build_iam_v4_callback_url


def validate_settings():
    """Validate the selected IAM configuration without making a network request."""

    if settings.IAM_VERSION not in {"v3", "v4"}:
        raise ImproperlyConfigured("BKAPP_IAM_VERSION must be v3 or v4")
    if settings.IAM_VERSION == "v3":
        if settings.ENABLE_MULTI_TENANT_MODE and not settings.IAM_V3_GATEWAY:
            raise ImproperlyConfigured("Multi-tenant IAM V3 requires an IAM gateway")
        identity = (settings.IAM_V3_APP_CODE, settings.IAM_V3_APP_SECRET, settings.BK_IAM_SYSTEM_ID)
        if not all(value and value.strip() for value in identity):
            raise ImproperlyConfigured("missing IAM V3 credentials or system ID")
        endpoints = (
            [settings.IAM_V3_GATEWAY]
            if settings.IAM_V3_GATEWAY
            else [settings.IAM_V3_INNER_HOST, settings.BK_PAAS_ESB_HOST]
        )
        if not all(endpoint and endpoint.startswith(("https://", "http://")) for endpoint in endpoints):
            raise ImproperlyConfigured("configure the V3 gateway or both IAM and ESB endpoints")
        return

    chunk_size = settings.IAM_V4_BATCH_AUTH_CHUNK_SIZE
    if not isinstance(chunk_size, int) or chunk_size < 1 or chunk_size > 20:
        raise ImproperlyConfigured("IAM_V4_BATCH_AUTH_CHUNK_SIZE must be between 1 and 20")

    timeout = settings.IAM_V4_REQUEST_TIMEOUT
    if not isinstance(timeout, int) or timeout < 1:
        raise ImproperlyConfigured("IAM_V4_REQUEST_TIMEOUT must be a positive integer")

    tenant_header = settings.IAM_V4_TENANT_HEADER
    if not isinstance(tenant_header, str) or not tenant_header.strip():
        raise ImproperlyConfigured("IAM_V4_TENANT_HEADER must not be empty")

    if getattr(settings, "RUN_MODE", "") in {"PRODUCT", "STAGING"}:
        required = {
            "BK_APP_CODE": settings.BK_APP_CODE,
            "BK_APP_SECRET": settings.BK_APP_SECRET,
            "BK_IAM_SYSTEM_ID": settings.BK_IAM_SYSTEM_ID,
            "BKIAM_APIGW_NAME": settings.BKIAM_APIGW_NAME,
            "IAM V4 endpoint": build_iam_v4_api_url(),
            "IAM V4 gateway callback": build_iam_v4_callback_url(),
            "IAM V4 model tenant": getattr(settings, "IAM_V4_MODEL_REGISTRATION_TENANT_ID", ""),
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ImproperlyConfigured("missing IAM V4 settings: {}".format(", ".join(missing)))


class IamAuthConfig(AppConfig):
    name = "gcloud.iam_auth"

    def ready(self):
        validate_settings()
        if settings.IAM_VERSION == "v3":
            from gcloud.iam_auth.resource_creator_action import common_flow, flow, mini_app, periodic_task  # noqa
            from gcloud.iam_auth.signals.handlers import user_enter_handler  # noqa
