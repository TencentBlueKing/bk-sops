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
import os

from apigw_manager.apigw.authentication import ApiGatewayJWTGenericMiddleware
from apigw_manager.apigw.providers import JWTTokenInvalid
from django.conf import settings
from django.contrib import auth
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.models import AnonymousUser
from django.http import JsonResponse

from gcloud.core.utils.sites.open.tenant_tools import set_current_tenant_id
from gcloud.iam_auth.resource_api_v4.auth import is_gateway_callback, is_v4_callback_request

logger = logging.getLogger("root")


def _get_cross_tenant_app_codes():
    raw = getattr(settings, "APIGW_CROSS_TENANT_APP_CODES", None)
    if raw is None:
        raw = os.getenv("BKAPP_APIGW_CROSS_TENANT_APP_CODES", "")
    if isinstance(raw, (list, tuple, set, frozenset)):
        return {str(code).strip() for code in raw if str(code).strip()}
    return {code.strip() for code in str(raw).split(",") if code.strip()}


def _allow_unlisted_global_apps():
    raw = getattr(settings, "APIGW_ALLOW_UNLISTED_GLOBAL_APPS", None)
    if raw is not None:
        return bool(raw)
    return os.getenv("BKAPP_APIGW_ALLOW_UNLISTED_GLOBAL_APPS", "").strip().lower() in ("1", "true", "yes")


class CustomUserModelBackend(ModelBackend):
    """Get users by username"""

    def __init__(self):
        super().__init__()

        user_model = get_user_model()

        # 未将用户保存到 db，防止未预期添加用户数据
        # 未查询 db 中用户，因用户可能在 db 中不存在
        self.user_maker = lambda username: user_model(**{user_model.USERNAME_FIELD: username})

    def make_anonymous_user(self, bk_username=None):
        user = AnonymousUser()
        user.username = bk_username  # type: ignore
        # set the tenant_id
        user.tenant_id = ""  # type: ignore
        return user

    def authenticate(self, request, gateway_name, bk_username, tenant_id, verified, **credentials):
        # if not verified:
        #     return self.make_anonymous_user(bk_username=bk_username)

        user = self.user_maker(bk_username)
        user.tenant_id = tenant_id  # type: ignore
        return user


class ApiGatewayJWTMiddleware(ApiGatewayJWTGenericMiddleware):
    def __call__(self, request):
        try:
            return super().__call__(request)
        except JWTTokenInvalid:
            # SDK 在进入视图之前验签，只有 V4 资源回调需要转换为 IAM 的错误响应。
            if not is_v4_callback_request(request):
                raise
            from gcloud.iam_auth.resource_api_v4.dispatcher import unauthorized_response

            return unauthorized_response(request.META.get("HTTP_X_REQUEST_ID", ""))


class ApiGatewayJWTUserMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def get_user(self, request, gateway_name=None, bk_username=None, tenant_id=None, verified=False, **credentials):
        # 传递 gateway_name 参数的用途：
        # 1. 来明确标识这个请求来自于网关
        # 2. 用户已经过认证，后端无需再认证
        # 3. 避免非预期调用激活对应后端使得用户认证被绕过
        return auth.authenticate(
            request,
            gateway_name=gateway_name,
            bk_username=bk_username,
            tenant_id=tenant_id,
            verified=verified,
            **credentials,
        )

    def __call__(self, request):
        jwt_info = getattr(request, "jwt", None)
        if not jwt_info:
            return self.get_response(request)

        # skip when authenticated
        if hasattr(request, "user") and request.user.is_authenticated:
            return self.get_response(request)

        payload = getattr(jwt_info, "payload", None) or {}
        jwt_user = (payload.get("user") or {}).copy()
        jwt_user.setdefault("bk_username", jwt_user.pop("username", None))
        jwt_user_tenant_id = (jwt_user.get("tenant_id") or "").strip()

        app = getattr(request, "app", None)
        jwt_app = payload.get("app") or {}
        app_code = (
            getattr(app, "bk_app_code", None) or jwt_app.get("bk_app_code") or jwt_app.get("app_code") or ""
        ).strip()
        app_tenant_mode = (getattr(app, "tenant_mode", None) or jwt_app.get("tenant_mode") or "").strip()
        app_tenant_id = (getattr(app, "tenant_id", None) or jwt_app.get("tenant_id") or "").strip()
        header_tenant_id = (request.headers.get("X-Bk-Tenant-Id") or "").strip()

        if app_tenant_mode == "single":
            if not app_tenant_id:
                return JsonResponse({"result": False, "message": "app tenant_id is missing"}, status=403)
            if jwt_user_tenant_id and jwt_user_tenant_id != app_tenant_id:
                return JsonResponse(
                    {"result": False, "message": "user tenant_id does not match app tenant"}, status=403
                )
            if header_tenant_id and header_tenant_id != app_tenant_id:
                return JsonResponse({"result": False, "message": "tenant_id does not match app tenant"}, status=403)
            tenant_id = app_tenant_id
        elif app_tenant_mode == "global":
            if jwt_user_tenant_id:
                if header_tenant_id and header_tenant_id != jwt_user_tenant_id:
                    return JsonResponse(
                        {"result": False, "message": "tenant_id does not match user tenant"}, status=403
                    )
                tenant_id = jwt_user_tenant_id
            elif settings.ENABLE_MULTI_TENANT_MODE:
                if not header_tenant_id:
                    return JsonResponse({"result": False, "message": "X-Bk-Tenant-Id header is required"}, status=403)
                allowed_global_apps = _get_cross_tenant_app_codes()
                if (
                    app_code not in allowed_global_apps
                    and not _allow_unlisted_global_apps()
                    and not is_gateway_callback(request)
                ):
                    return JsonResponse(
                        {"result": False, "message": "app is not allowed to specify tenant"}, status=403
                    )
                tenant_id = header_tenant_id
            else:
                tenant_id = header_tenant_id or "default"
        else:
            # 租户模式缺失或非预期值时，仅依据已签名载荷中的租户信息确定范围
            if jwt_user_tenant_id:
                if header_tenant_id and header_tenant_id != jwt_user_tenant_id:
                    return JsonResponse(
                        {"result": False, "message": "tenant_id does not match user tenant"}, status=403
                    )
                tenant_id = jwt_user_tenant_id
            elif app_tenant_id:
                if header_tenant_id and header_tenant_id != app_tenant_id:
                    return JsonResponse({"result": False, "message": "tenant_id does not match app tenant"}, status=403)
                tenant_id = app_tenant_id
            elif settings.ENABLE_MULTI_TENANT_MODE:
                return JsonResponse(
                    {"result": False, "message": "app tenant_mode is missing or unsupported"}, status=403
                )
            else:
                tenant_id = header_tenant_id or "default"

        jwt_user["tenant_id"] = tenant_id

        request.user = self.get_user(request, gateway_name=getattr(jwt_info, "gateway_name", None), **jwt_user)
        set_current_tenant_id(tenant_id or "")
        return self.get_response(request)
