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

from django.conf import settings
from django.contrib import auth
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.models import AnonymousUser
from django.http import JsonResponse

from gcloud.core.utils.sites.open.tenant_tools import get_current_tenant_id, set_current_tenant_id

logger = logging.getLogger("root")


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


class ApiGatewayJWTUserMiddleware:
    """从网关 JWT 注入请求用户，并把租户同步到线程上下文。"""

    # PaaS 的应用租户模式：single 表示应用只服务所属租户，global 表示可跨租户服务
    TENANT_MODE_SINGLE = "single"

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

    @staticmethod
    def _resolve_tenant_id(request, header_tenant_id):
        """确定请求租户：单租户应用以应用所属租户为准，其余以网关下发的租户头为准。

        头为空且非多租户部署时沿用线程已确定的租户(TenantMiddleware 写入的 default)，
        不能返回空串，否则会把 default 覆盖成空租户。

        Returns:
            (tenant_id, error_response)：error_response 非空时调用方应直接返回该响应。
        """
        app = getattr(request, "app", None)
        app_tenant_id = (getattr(app, "tenant_id", "") or "") if app is not None else ""
        tenant_mode = (getattr(app, "tenant_mode", "") or "") if app is not None else ""

        # 单租户应用只能操作所属租户：租户头缺失时用应用租户兜底，不一致则拒绝。
        if app_tenant_id and tenant_mode == ApiGatewayJWTUserMiddleware.TENANT_MODE_SINGLE:
            if not header_tenant_id:
                return app_tenant_id, None
            if header_tenant_id != app_tenant_id:
                logger.warning(
                    "[apigw] tenant mismatch, app=%s app_tenant=%s header_tenant=%s",
                    getattr(app, "bk_app_code", ""),
                    app_tenant_id,
                    header_tenant_id,
                )
                return "", JsonResponse(
                    {"result": False, "message": "tenant does not match the calling app"}, status=403
                )

        # 多租户模式下不允许空租户：空租户会让 get_current_tenant_id() 的写入落到无租户数据。
        if getattr(settings, "ENABLE_MULTI_TENANT_MODE", False) and not header_tenant_id:
            logger.warning("[apigw] tenant is missing, app=%s", getattr(app, "bk_app_code", ""))
            return "", JsonResponse({"result": False, "message": "tenant is required"}, status=403)

        return header_tenant_id or get_current_tenant_id(), None

    def __call__(self, request):
        jwt_info = getattr(request, "jwt", None)
        if not jwt_info:
            return self.get_response(request)

        # skip when authenticated
        if hasattr(request, "user") and request.user.is_authenticated:
            return self.get_response(request)

        jwt_user = (jwt_info.payload.get("user") or {}).copy()
        jwt_user.setdefault("bk_username", jwt_user.pop("username", None))
        header_tenant_id = request.headers.get("X-Bk-Tenant-Id") or ""
        tenant_id, error_response = self._resolve_tenant_id(request, header_tenant_id)
        if error_response is not None:
            return error_response

        jwt_user["tenant_id"] = tenant_id
        request.user = self.get_user(request, gateway_name=jwt_info.gateway_name, **jwt_user)
        # APIGW 请求在 TenantMiddleware 之后才注入用户，线程租户此时还是空串；
        # 不同步会让依赖 get_current_tenant_id() 的写入落成空租户（SOPS-11）。
        set_current_tenant_id(tenant_id)
        return self.get_response(request)
