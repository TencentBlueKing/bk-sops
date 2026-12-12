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

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.http import HttpResponse
from django.test import SimpleTestCase, override_settings

from gcloud.utils.middleware import ApiGatewayJWTUserMiddleware


def _make_request(headers=None, app=None, jwt_payload=None):
    return SimpleNamespace(
        headers=headers or {},
        app=app,
        jwt=SimpleNamespace(gateway_name="bk-sops", payload=jwt_payload or {"user": {"username": "alice"}}),
        user=SimpleNamespace(is_authenticated=False),
    )


class ApiGatewayJWTUserMiddlewareTestCase(SimpleTestCase):
    def setUp(self):
        self.middleware = ApiGatewayJWTUserMiddleware(lambda request: HttpResponse("ok"))

    @patch("gcloud.utils.middleware.set_current_tenant_id")
    @patch.object(ApiGatewayJWTUserMiddleware, "get_user")
    def test_single_tenant_app_uses_app_tenant_when_header_absent(self, mock_get_user, mock_set_tenant):
        mock_get_user.return_value = MagicMock(username="alice", tenant_id="tenant-a")
        app = SimpleNamespace(bk_app_code="app1", tenant_mode="single", tenant_id="tenant-a")
        req = _make_request(headers={}, app=app)

        resp = self.middleware(req)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(mock_get_user.call_args.kwargs["tenant_id"], "tenant-a")
        mock_set_tenant.assert_called_once_with("tenant-a")

    @patch("gcloud.utils.middleware.set_current_tenant_id")
    @patch.object(ApiGatewayJWTUserMiddleware, "get_user")
    def test_single_tenant_app_rejects_mismatched_header(self, mock_get_user, mock_set_tenant):
        app = SimpleNamespace(bk_app_code="app1", tenant_mode="single", tenant_id="tenant-a")
        req = _make_request(headers={"X-Bk-Tenant-Id": "tenant-b"}, app=app)

        resp = self.middleware(req)

        self.assertEqual(resp.status_code, 403)
        mock_get_user.assert_not_called()
        mock_set_tenant.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    @patch("gcloud.utils.middleware.set_current_tenant_id")
    @patch.object(ApiGatewayJWTUserMiddleware, "get_user")
    def test_multi_tenant_mode_rejects_missing_tenant_header(self, mock_get_user, mock_set_tenant):
        app = SimpleNamespace(bk_app_code="global_app", tenant_mode="global", tenant_id="")
        req = _make_request(headers={}, app=app)

        resp = self.middleware(req)

        self.assertEqual(resp.status_code, 403)
        mock_get_user.assert_not_called()
        mock_set_tenant.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    @patch("gcloud.utils.middleware.set_current_tenant_id")
    @patch.object(ApiGatewayJWTUserMiddleware, "get_user")
    def test_multi_tenant_mode_syncs_thread_local_tenant(self, mock_get_user, mock_set_tenant):
        mock_get_user.return_value = MagicMock(username="alice", tenant_id="tenant-c")
        app = SimpleNamespace(bk_app_code="global_app", tenant_mode="global", tenant_id="")
        req = _make_request(headers={"X-Bk-Tenant-Id": "tenant-c"}, app=app)

        resp = self.middleware(req)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(mock_get_user.call_args.kwargs["tenant_id"], "tenant-c")
        mock_set_tenant.assert_called_once_with("tenant-c")
