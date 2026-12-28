from unittest import mock

from django.test import SimpleTestCase, override_settings

from gcloud.core.middlewares import TenantMiddleware
from gcloud.core.utils.sites.open.tenant_tools import get_current_tenant_id


class TenantMiddlewareTest(SimpleTestCase):
    def setUp(self):
        self.middleware = TenantMiddleware(lambda request: None)

    @override_settings(ENABLE_MULTI_TENANT_MODE=True, SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"))
    @mock.patch("gcloud.core.utils.sites.open.tenant_tools.set_current_tenant_id")
    @mock.patch("gcloud.core.middlewares.get_bk_token_userinfo")
    def test_recovers_missing_tenant_from_current_bk_token(self, get_userinfo, set_tenant):
        get_userinfo.return_value = {"bk_username": "user-id", "tenant_id": "tenant-a"}
        user = mock.Mock(username="user-id", tenant_id="default", is_authenticated=True)
        request = mock.Mock(user=user, COOKIES={"bk_token": "token"})

        self.middleware.process_request(request)

        self.assertEqual(user.tenant_id, "tenant-a")
        user.save.assert_called_once_with(update_fields=["tenant_id"])
        set_tenant.assert_called_once_with("tenant-a")

    @override_settings(ENABLE_MULTI_TENANT_MODE=True, SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"))
    @mock.patch("gcloud.core.utils.sites.open.tenant_tools.set_current_tenant_id")
    @mock.patch("gcloud.core.middlewares.get_bk_token_userinfo")
    def test_does_not_accept_tenant_for_a_different_subject(self, get_userinfo, set_tenant):
        get_userinfo.return_value = {"bk_username": "another-user", "tenant_id": "tenant-a"}
        user = mock.Mock(username="user-id", tenant_id="", is_authenticated=True)
        request = mock.Mock(user=user, COOKIES={"bk_token": "token"})

        self.middleware.process_request(request)

        user.save.assert_not_called()
        set_tenant.assert_called_once_with("")
        # 登录中间件切换到已确认租户的新账号后，不应再拒绝请求。
        request.user = mock.Mock(is_authenticated=True, username="another-user", tenant_id="tenant-a")
        self.assertIsNone(self.middleware.process_view(request, None, (), {}))

    @override_settings(ENABLE_MULTI_TENANT_MODE=False, SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"))
    @mock.patch("gcloud.core.utils.sites.open.tenant_tools.set_current_tenant_id")
    def test_keeps_legacy_default_for_single_tenant_mode(self, set_tenant):
        user = mock.Mock(tenant_id="", is_authenticated=True)
        request = mock.Mock(user=user)

        self.middleware.process_request(request)

        self.assertEqual(user.tenant_id, "default")
        set_tenant.assert_called_once_with("default")

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    @mock.patch("gcloud.core.middlewares.get_bk_token_userinfo")
    def test_unresolved_session_cannot_use_default_tenant(self, get_userinfo):
        for version in ("v3", "v4"):
            for info in (None, {"bk_username": "other", "tenant_id": "a"}, {"bk_username": "user"}):
                with self.subTest(version=version, info=info), self.settings(IAM_VERSION=version):
                    get_userinfo.return_value = info
                    user = mock.Mock(username="user", tenant_id="default", is_authenticated=True)
                    request = mock.Mock(user=user, COOKIES={"bk_token": "token"})
                    try:
                        self.middleware.process_request(request)
                        self.assertEqual(user.tenant_id, "")
                        self.assertEqual(get_current_tenant_id(), "")
                        self.assertEqual(self.middleware.process_view(request, None, (), {}).status_code, 403)
                        user.save.assert_not_called()
                    finally:
                        self.middleware.process_response(request, None)

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    @mock.patch("gcloud.core.middlewares.get_bk_token_userinfo")
    def test_confirmed_default_tenant_remains_valid(self, get_userinfo):
        get_userinfo.return_value = {"bk_username": "user", "tenant_id": "default"}
        user = mock.Mock(username="user", tenant_id="default", is_authenticated=True)
        request = mock.Mock(user=user, COOKIES={"bk_token": "token"})
        try:
            self.middleware.process_request(request)
            self.assertIsNone(self.middleware.process_view(request, None, (), {}))
            self.assertEqual(user.tenant_id, "default")
            self.assertEqual(get_current_tenant_id(), "default")
        finally:
            self.middleware.process_response(request, None)

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    @mock.patch("gcloud.core.middlewares.get_bk_token_userinfo")
    def test_missing_token_rejects_stale_session_but_allows_anonymous_login(self, get_userinfo):
        for authenticated in (False, True):
            with self.subTest(authenticated=authenticated):
                user = mock.Mock(tenant_id="default" if authenticated else "", is_authenticated=authenticated)
                request = mock.Mock(user=user, COOKIES={})
                try:
                    self.middleware.process_request(request)
                    response = self.middleware.process_view(request, None, (), {})
                    if authenticated:
                        self.assertEqual(response.status_code, 403)
                        self.assertEqual(user.tenant_id, "")
                    else:
                        self.assertIsNone(response)
                    user.save.assert_not_called()
                finally:
                    self.middleware.process_response(request, None)
        get_userinfo.assert_not_called()
