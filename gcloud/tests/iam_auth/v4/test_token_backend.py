import json
from unittest import mock

from blueapps.account.components.bk_ticket.backends import TicketBackend
from blueapps.account.components.bk_ticket.middlewares import LoginRequiredMiddleware as TicketLoginMiddleware
from blueapps.account.components.bk_token.middlewares import LoginRequiredMiddleware
from blueapps.conf.default_settings import AUTHENTICATION_BACKENDS as BLUEAPPS_BACKENDS
from django.conf import settings
from django.contrib.auth import authenticate
from django.contrib.auth.middleware import AuthenticationMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from config.default import resolve_authentication_backends
from gcloud.core.middlewares import TenantMiddleware
from gcloud.core.utils.sites.open.tenant_tools import get_current_tenant_id
from gcloud.iam_auth import IAMMeta, PermissionCheck, PermissionService
from gcloud.utils.timezone import get_user_timezone
from gcloud.utils.token_backend import TenantAwareTokenBackend, get_bk_token_userinfo


@override_settings(
    ENABLE_MULTI_TENANT_MODE=True,
    APP_CODE="bk_sops",
    SECRET_KEY="secret",
    BK_API_URL_TMPL="https://api.example.test/api/{api_name}",
)
class TokenUserinfoTest(SimpleTestCase):
    @mock.patch("gcloud.utils.token_backend.requests.get")
    def test_global_app_uses_system_tenant_without_extra_environment_variable(self, request_get):
        response = request_get.return_value
        response.status_code = 200
        response.json.return_value = {"data": {"bk_username": "admin", "tenant_id": "tenant-a"}}

        with mock.patch.dict("os.environ", {"BKPAAS_APP_TENANT_ID": ""}):
            result = get_bk_token_userinfo("token")

        self.assertEqual(result["tenant_id"], "tenant-a")
        _, kwargs = request_get.call_args
        self.assertEqual(kwargs["headers"]["X-Bk-Tenant-Id"], "system")
        self.assertEqual(
            json.loads(kwargs["headers"]["X-Bkapi-Authorization"]),
            {"bk_app_code": "bk_sops", "bk_app_secret": "secret"},
        )

    @mock.patch("gcloud.utils.token_backend.requests.get")
    def test_single_tenant_app_uses_platform_tenant(self, request_get):
        response = request_get.return_value
        response.status_code = 200
        response.json.return_value = {"data": {"bk_username": "user", "tenant_id": "tenant-a"}}

        with mock.patch.dict("os.environ", {"BKPAAS_APP_TENANT_ID": "tenant-a"}):
            get_bk_token_userinfo("token")

        self.assertEqual(request_get.call_args.kwargs["headers"]["X-Bk-Tenant-Id"], "tenant-a")

    @mock.patch("gcloud.utils.token_backend.requests.get")
    def test_rejected_token_returns_none(self, request_get):
        response = request_get.return_value
        response.status_code = 401
        response.json.return_value = {"code": 1302100, "message": "invalid token", "request_id": "request-id"}

        with mock.patch.dict("os.environ", {"BKPAAS_APP_TENANT_ID": ""}):
            result = get_bk_token_userinfo("token")

        self.assertIsNone(result)

    @mock.patch("gcloud.utils.token_backend.get_user_model")
    @mock.patch("gcloud.utils.token_backend.get_bk_token_userinfo")
    def test_backend_persists_the_user_tenant_returned_by_bk_login(self, get_userinfo, get_user_model):
        get_userinfo.return_value = {
            "bk_username": "user",
            "display_name": "User",
            "tenant_id": "tenant-a",
            "bk_role": "0",
        }
        user = mock.Mock(is_superuser=False, is_staff=False)
        get_user_model.return_value.objects.get_or_create.return_value = (user, True)

        result = TenantAwareTokenBackend().authenticate(bk_token="token")

        self.assertIs(result, user)
        self.assertEqual(user.tenant_id, "tenant-a")
        user.save.assert_called_once_with()

    @mock.patch("gcloud.utils.token_backend.get_user_model")
    @mock.patch("gcloud.utils.token_backend.get_bk_token_userinfo")
    def test_backend_accepts_role_field_for_platform_admin(self, get_userinfo, get_user_model):
        get_userinfo.return_value = {
            "bk_username": "admin",
            "tenant_id": "tenant-a",
            "role": "1",
        }
        user = mock.Mock(is_superuser=False, is_staff=False)
        get_user_model.return_value.objects.get_or_create.return_value = (user, True)

        TenantAwareTokenBackend().authenticate(bk_token="token")

        self.assertTrue(user.is_superuser)
        self.assertTrue(user.is_staff)


class SiteBackendTest(SimpleTestCase):
    def test_non_token_sites_keep_framework_backends_in_order(self):
        for site in ("ieod", "tencent"):
            with self.subTest(site=site):
                self.assertEqual(
                    resolve_authentication_backends(BLUEAPPS_BACKENDS, site),
                    BLUEAPPS_BACKENDS + ("gcloud.utils.middleware.CustomUserModelBackend",),
                )


@override_settings(AUTHENTICATION_BACKENDS=resolve_authentication_backends(BLUEAPPS_BACKENDS, "ieod"))
class TicketLoginTest(TestCase):
    def setUp(self):
        # 本地测试默认使用 open 站点，模拟 BlueApps 在 ieod 站点解析出的认证类。
        self.enterContext(mock.patch("blueapps.account.backends.UserBackend", TicketBackend))
        self.verify = self.enterContext(mock.patch.object(TicketBackend, "verify_bk_ticket"))

    def test_ticket_login_and_session_reuse(self):
        self.verify.return_value = True, {"username": "ticket-user", "avatar_url": ""}
        login = TicketLoginMiddleware(lambda req: None)
        session_key = None
        for _ in range(2):
            request = RequestFactory().get("/")
            request.COOKIES["bk_ticket"] = "test-ticket"
            if session_key:
                request.COOKIES[settings.SESSION_COOKIE_NAME] = session_key
            SessionMiddleware(lambda req: None).process_request(request)
            AuthenticationMiddleware(lambda req: None).process_request(request)
            self.assertIsNotNone(login.authenticate(request))
            self.assertEqual(request.user.username, "ticket-user")
            if session_key:
                self.verify.assert_not_called()
                self.assertEqual(request.session.session_key, session_key)
            else:
                self.verify.assert_called()
                self.verify.reset_mock()
            request.session.save()
            session_key = request.session.session_key

    def test_rejected_ticket_does_not_login(self):
        self.verify.return_value = False, {}
        self.assertIsNone(authenticate(request=RequestFactory().get("/"), bk_ticket="invalid"))
        self.verify.assert_called_once()


@override_settings(
    ENABLE_MULTI_TENANT_MODE=False,
    BK_API_URL_TMPL="https://api.example.test/api/{api_name}",
    SECRET_KEY="a" * 16,
)
class LoginCompatibilityTest(TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict("os.environ", BKPAAS_MULTI_TENANT_MODE="false", BKPAAS_ESB_ENABLED=""))
        self.esb = self.enterContext(mock.patch("blueapps.account.components.bk_token.verification_strategy.client"))
        self.gateway = self.enterContext(mock.patch("gcloud.utils.token_backend.requests.get"))
        self.gateway.return_value.status_code = 502
        self.gateway.return_value.json.return_value = {"code": 1650200}
        self.esb.bk_login.is_login.return_value = {"result": True, "data": {"bk_username": "user"}}
        self.esb.bk_login.get_user.return_value = {
            "result": True,
            "data": {"bk_username": "user", "bk_role": "0", "time_zone": "Asia/Shanghai"},
        }

    def login_and_revisit(self, expected_tenant="default", session_key=None):
        login = LoginRequiredMiddleware(lambda req: None)
        tenant = TenantMiddleware(lambda req: None)
        for _ in range(2):
            request = RequestFactory().get("/")
            request.COOKIES["bk_token"] = "token"
            if session_key:
                request.COOKIES[settings.SESSION_COOKIE_NAME] = session_key
            SessionMiddleware(lambda req: None).process_request(request)
            AuthenticationMiddleware(lambda req: None).process_request(request)
            tenant.process_request(request)
            try:
                # LoginExemptMixin 会跨用例替换 process_view，直接验证实际认证及会话复用。
                self.assertIsNotNone(login.authenticate(request))
                self.assertEqual(request.user.username, "user")
                self.assertEqual(request.user.tenant_id, expected_tenant)
                self.assertEqual(get_current_tenant_id(), expected_tenant)
                response = tenant.process_view(request, None, (), {})
                if expected_tenant:
                    self.assertIsNone(response)
                else:
                    self.assertEqual(response.status_code, 403)
                request.session.save()
                session_key = request.session.session_key
            finally:
                tenant.process_response(request, None)
        return request

    def test_single_tenant_login_and_next_request_use_the_same_session(self):
        for version in ("v3", "v4", "v3"):
            with self.subTest(version=version), self.settings(IAM_VERSION=version):
                request = self.login_and_revisit()
                self.assertFalse(request.user.is_superuser)
                self.assertEqual(get_user_timezone(request, use_cache=False), "Asia/Shanghai")
        self.gateway.assert_not_called()
        self.assertEqual(self.esb.bk_login.is_login.call_count, 3)

    @override_settings(ENABLE_MULTI_TENANT_MODE=True, IAM_VERSION="v4")
    def test_missing_gateway_tenant_does_not_grant_default_tenant(self):
        self.gateway.return_value.status_code = 200
        self.gateway.return_value.json.return_value = {"data": {"bk_username": "user"}}
        self.login_and_revisit("")
        self.esb.bk_login.is_login.assert_not_called()

    def test_esb_user_lookup_failure_does_not_login(self):
        self.esb.bk_login.get_user.return_value = {"result": False}
        self.assertIsNone(authenticate(bk_token="token"))
        self.gateway.assert_not_called()

    def test_esb_rejection_does_not_retry_through_gateway(self):
        self.esb.bk_login.is_login.return_value = {"result": False}
        self.assertIsNone(authenticate(bk_token="invalid"))
        self.esb.bk_login.get_user.assert_not_called()
        self.gateway.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=True, IAM_VERSION="v4")
    def test_multitenant_gateway_rejection_never_falls_back_to_esb(self):
        with mock.patch.dict("os.environ", BKPAAS_ESB_ENABLED="true"):
            self.assertIsNone(authenticate(bk_token="invalid"))
        self.gateway.assert_called_once()
        self.esb.bk_login.is_login.assert_not_called()

    @override_settings(IAM_VERSION="v4")
    def test_gateway_login_preserves_tenant_and_does_not_use_esb(self):
        self.gateway.return_value.status_code = 200
        self.gateway.return_value.json.return_value = {"data": {"bk_username": "user", "tenant_id": "tenant-a"}}
        for multi, esb in ((False, "false"), (True, "")):
            with self.subTest(multi=multi), self.settings(ENABLE_MULTI_TENANT_MODE=multi), mock.patch.dict(
                "os.environ", BKPAAS_ESB_ENABLED=esb, BKPAAS_MULTI_TENANT_MODE=str(multi), BKPAAS_APP_TENANT_ID=""
            ):
                request = self.login_and_revisit("tenant-a")
                self.assertEqual(self.gateway.call_args.kwargs["headers"]["X-Bk-Tenant-Id"], "system")
                with mock.patch("gcloud.utils.timezone.get_client_by_request") as client:
                    lookup = client.return_value.api.get_bk_token_userinfo
                    lookup.return_value = {"data": {"time_zone": "UTC"}}
                    self.assertEqual(get_user_timezone(request, use_cache=False), "UTC")
                    lookup.assert_called_once_with({"bk_token": "token"}, headers={"X-Bk-Tenant-Id": "tenant-a"})
        self.assertEqual(self.gateway.call_count, 2)
        self.esb.bk_login.is_login.assert_not_called()

    @mock.patch.dict("os.environ", BKPAAS_ESB_ENABLED="false")
    def test_single_tenant_gateway_session_switches_iam_without_rewriting_login_tenant(self):
        self.gateway.return_value.status_code = 200
        self.gateway.return_value.json.return_value = {"data": {"bk_username": "user", "tenant_id": "tenant-a"}}
        session_key = None
        for version, expected in (("v3", "default"), ("v4", "tenant-a"), ("v3", "default")):
            with self.subTest(version=version), self.settings(IAM_VERSION=version):
                request = self.login_and_revisit(expected, session_key)
                session_key = request.session.session_key
                endpoint = "v3.IAM.is_allowed" if version == "v3" else "v4.IAMV4Client.direct_auth"
                with mock.patch(f"gcloud.iam_auth.{endpoint}", return_value=False) as check:
                    self.assertFalse(
                        PermissionService().is_allowed(
                            request.user.username, request.user.tenant_id, PermissionCheck(IAMMeta.ADMIN_VIEW_ACTION)
                        )
                    )
                    check.assert_called_once()
                    if version == "v4":
                        self.assertEqual(check.call_args.args[0], "tenant-a")
                with mock.patch("gcloud.utils.timezone.get_client_by_request") as client:
                    lookup = client.return_value.api.get_bk_token_userinfo
                    lookup.return_value = {"data": {"time_zone": "UTC"}}
                    self.assertEqual(get_user_timezone(request, use_cache=False), "UTC")
                    lookup.assert_called_once_with({"bk_token": "token"}, headers={"X-Bk-Tenant-Id": "tenant-a"})
                request.user.refresh_from_db()
                self.assertEqual(request.user.tenant_id, "tenant-a")
        self.gateway.assert_called_once()
