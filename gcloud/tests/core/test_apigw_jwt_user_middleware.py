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
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, override_settings

from gcloud.utils.middleware import ApiGatewayJWTUserMiddleware

MIDDLEWARE_MODULE = "gcloud.utils.middleware"


class ApiGatewayJWTUserMiddlewareTest(SimpleTestCase):
    """SOPS-11：APIGW 租户必须与调用应用绑定，且要同步到线程上下文。"""

    def setUp(self):
        self.middleware = ApiGatewayJWTUserMiddleware(lambda request: "ok")
        self.get_user = self.middleware.get_user = mock.MagicMock()

    def _request(self, tenant_header=None, app=None):
        request = SimpleNamespace(
            jwt=SimpleNamespace(payload={"user": {"username": "tester", "verified": True}}, gateway_name="bk_sops"),
            headers={} if tenant_header is None else {"X-Bk-Tenant-Id": tenant_header},
            app=app,
        )
        return request

    def _set_user(self, tenant_id):
        self.get_user.return_value = SimpleNamespace(username="tester", tenant_id=tenant_id, is_authenticated=True)

    @mock.patch(f"{MIDDLEWARE_MODULE}.set_current_tenant_id")
    def test_single_tenant_app_with_matching_tenant(self, set_tenant):
        self._set_user("tenant-a")
        app = SimpleNamespace(bk_app_code="bk_sops", tenant_id="tenant-a", tenant_mode="single")

        result = self.middleware(self._request("tenant-a", app))

        self.assertEqual(result, "ok")
        self.get_user.assert_called_once()
        self.assertEqual(self.get_user.call_args.kwargs["tenant_id"], "tenant-a")
        set_tenant.assert_called_once_with("tenant-a")

    @mock.patch(f"{MIDDLEWARE_MODULE}.set_current_tenant_id")
    def test_single_tenant_app_with_mismatched_tenant_is_rejected(self, set_tenant):
        self._set_user("tenant-b")
        app = SimpleNamespace(bk_app_code="bk_sops", tenant_id="tenant-a", tenant_mode="single")

        response = self.middleware(self._request("tenant-b", app))

        self.assertEqual(response.status_code, 403)
        self.assertFalse(json.loads(response.content)["result"])
        self.get_user.assert_not_called()
        set_tenant.assert_not_called()

    @mock.patch(f"{MIDDLEWARE_MODULE}.set_current_tenant_id")
    def test_global_app_can_use_other_tenant(self, set_tenant):
        self._set_user("tenant-b")
        app = SimpleNamespace(bk_app_code="bk_paas", tenant_id="tenant-a", tenant_mode="global")

        result = self.middleware(self._request("tenant-b", app))

        self.assertEqual(result, "ok")
        set_tenant.assert_called_once_with("tenant-b")

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    @mock.patch(f"{MIDDLEWARE_MODULE}.set_current_tenant_id")
    def test_single_tenant_app_uses_app_tenant_when_header_missing(self, set_tenant):
        self._set_user("tenant-a")
        app = SimpleNamespace(bk_app_code="bk_sops", tenant_id="tenant-a", tenant_mode="single")

        result = self.middleware(self._request(None, app))

        self.assertEqual(result, "ok")
        self.assertEqual(self.get_user.call_args.kwargs["tenant_id"], "tenant-a")
        set_tenant.assert_called_once_with("tenant-a")

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    @mock.patch(f"{MIDDLEWARE_MODULE}.set_current_tenant_id")
    def test_missing_tenant_in_multi_tenant_mode_is_rejected(self, set_tenant):
        self._set_user("")

        response = self.middleware(self._request(None, None))

        self.assertEqual(response.status_code, 403)
        self.assertFalse(json.loads(response.content)["result"])
        self.get_user.assert_not_called()
        set_tenant.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    @mock.patch(f"{MIDDLEWARE_MODULE}.get_current_tenant_id", return_value="default")
    @mock.patch(f"{MIDDLEWARE_MODULE}.set_current_tenant_id")
    def test_missing_tenant_in_single_tenant_mode_falls_back_to_thread_tenant(self, set_tenant, get_tenant):
        """非多租户部署没有租户头时，必须沿用 TenantMiddleware 写入线程的 default，
        不能注入空租户，否则依赖 get_current_tenant_id() 的写入会落成无主数据。"""
        self._set_user("default")

        result = self.middleware(self._request(None, None))

        self.assertEqual(result, "ok")
        self.assertEqual(self.get_user.call_args.kwargs["tenant_id"], "default")
        set_tenant.assert_called_once_with("default")

    @mock.patch(f"{MIDDLEWARE_MODULE}.set_current_tenant_id")
    def test_request_without_jwt_passes_through(self, set_tenant):
        request = SimpleNamespace(headers={})

        result = self.middleware(request)

        self.assertEqual(result, "ok")
        set_tenant.assert_not_called()
