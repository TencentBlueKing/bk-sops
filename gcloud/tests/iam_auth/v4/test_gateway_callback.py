import json
from pathlib import Path
from unittest.mock import patch

import jwt
from apigw_manager.apigw.authentication import ApiGatewayJWTAppMiddleware, ApiGatewayJWTGenericMiddleware
from apigw_manager.apigw.helper import Definition
from apigw_manager.apigw.providers import JWTTokenInvalid
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import Resolver404, resolve

from gcloud.core.models import Project
from gcloud.core.utils.sites.open.tenant_tools import _thread_locals
from gcloud.iam_auth.domains import IAM_V4_CALLBACK_PATH
from gcloud.iam_auth.exceptions import IAMV4ProtocolError
from gcloud.iam_auth.model_registration import ensure_switch_model
from gcloud.iam_auth.model_validation import load_models
from gcloud.iam_auth.resource_api_v4.dispatcher import resource_callback
from gcloud.utils.middleware import ApiGatewayJWTUserMiddleware


class CallbackRouteTest(SimpleTestCase):
    def test_only_selected_callback_is_routed(self):
        active, inactive = "/iam/resource/api/v1/", IAM_V4_CALLBACK_PATH
        if settings.IAM_VERSION == "v4":
            active, inactive = inactive, active
        resolve(active)
        with self.assertRaises(Resolver404):
            resolve(inactive)


@override_settings(IAM_VERSION="v4", APIGW_CROSS_TENANT_APP_CODES=[], APIGW_ALLOW_UNLISTED_GLOBAL_APPS=False)
class GatewayCallbackTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.own = Project.objects.create(name="lookup-own", tenant_id="default")
        cls.other = Project.objects.create(name="lookup-other", tenant_id="other")

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.gateway = ApiGatewayJWTGenericMiddleware(
            ApiGatewayJWTAppMiddleware(ApiGatewayJWTUserMiddleware(resource_callback))
        )
        self.addCleanup(_thread_locals.__dict__.clear)

    def send(
        self,
        code,
        tenant="default",
        mode="global",
        app_tenant="",
        user_tenant="",
        verified=True,
        gateway="bk-sops",
        path=IAM_V4_CALLBACK_PATH,
        body=None,
    ):
        payload = {
            "app": {"app_code": code, "verified": verified, "tenant_mode": mode, "tenant_id": app_tenant},
            "user": {"tenant_id": user_tenant},
        }
        token = jwt.encode(payload, self.key, algorithm="RS512", headers={"kid": gateway})
        request = RequestFactory().post(
            path,
            body
            or {
                "type": "project",
                "method": "list_instance",
                "filter": {"keyword": "lookup-"},
                "page": {"page": 1, "page_size": 20},
            },
            content_type="application/json",
            HTTP_X_BKAPI_JWT=token,
            HTTP_X_BK_TENANT_ID=tenant,
            HTTP_X_REQUEST_ID="req-tenant",
        )
        with patch.object(self.gateway.provider.public_key_provider, "provide", return_value=self.key.public_key()):
            return self.gateway(request)

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    def test_rejects_wrong_signature(self):
        wrong_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        token = jwt.encode({"app": {"app_code": "bk_audit", "verified": True}}, wrong_key, algorithm="RS512")
        request = RequestFactory().post(IAM_V4_CALLBACK_PATH, HTTP_X_BKAPI_JWT=token, HTTP_X_BK_TENANT_ID="default")
        with patch.object(self.gateway.provider.public_key_provider, "provide", return_value=self.key.public_key()):
            with self.assertRaises(JWTTokenInvalid):
                self.gateway(request)

    def test_signed_list_and_fetch_are_tenant_scoped(self):
        for multi in (False, True):
            for code in ("bk_iam_v4", "bk_audit"):
                with self.subTest(multi=multi, code=code), override_settings(ENABLE_MULTI_TENANT_MODE=multi):
                    response = self.send(code)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(
                        json.loads(response.content)["data"]["results"],
                        [{"id": str(self.own.id), "display_name": self.own.name}],
                    )
                    response = self.send(
                        code,
                        body={
                            "type": "project",
                            "method": "fetch_instance_info",
                            "filter": {"ids": [self.own.id, self.other.id]},
                            "requires": ["display_name"],
                        },
                    )
                    self.assertEqual(
                        json.loads(response.content)["data"], [{"id": str(self.own.id), "display_name": self.own.name}]
                    )
        with override_settings(ENABLE_MULTI_TENANT_MODE=True):
            response = self.send("bk_audit", tenant="other")
            self.assertEqual(json.loads(response.content)["data"]["results"][0]["id"], str(self.other.id))

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_only_verified_apps_on_own_gateway(self):
        for args in (
            {"code": "other"},
            {"code": "bk_iam_v4", "verified": False},
            {"code": "bk_audit", "gateway": "other"},
        ):
            self.assertEqual(self.send(**args).status_code, 401)
        response = self.send("bk_iam_v4", tenant="")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response["X-Request-Id"], "req-tenant")
        self.assertEqual(json.loads(response.content)["error"]["code"], "TENANT_REQUIRED")
        request = RequestFactory().post(
            IAM_V4_CALLBACK_PATH,
            HTTP_AUTHORIZATION="Basic aaa",
            HTTP_X_BK_TENANT_ID="default",
            HTTP_X_BK_APP_CODE="bk_iam_v4",
        )
        self.assertEqual(self.gateway(request).status_code, 401)

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    def test_callback_exception_does_not_expand_other_interfaces(self):
        for kwargs in (
            {"path": "/apigw/get_task_list/"},
            {"tenant": ""},
            {"user_tenant": "other"},
            {"mode": "single", "app_tenant": "other"},
            {"mode": ""},
        ):
            self.assertEqual(self.send("bk_iam_v4", **kwargs).status_code, 403)
        self.assertEqual(self.send("bk_audit", mode="single", app_tenant="default").status_code, 200)
        with override_settings(IAM_VERSION="v3"):
            self.assertEqual(self.send("bk_iam_v4").status_code, 403)


@override_settings(
    BK_API_URL_TMPL="https://{api_name}.example.test/",
    BK_APIGW_STAGE_NAME="stage",
    BK_IAM_RESOURCE_API_HOST="https://app.example.test/bk-sops/",
)
class CallbackRegistrationTest(SimpleTestCase):
    def test_render_gateway_resource_and_grants(self):
        directory = Path(settings.BASE_DIR) / "gcloud/apigw/management/commands/data"
        for version in ("v3", "v4"):
            with override_settings(IAM_VERSION=version):
                paths = Definition.load_from(directory / "api-resources.yml", {"settings": settings}).loaded["paths"]
                grants = Definition.load_from(directory / "api-definition.yml", {"settings": settings}).loaded[
                    "grant_permissions"
                ]
                targets = [g for g in grants if "iam_resource_callback_v4" in g["resource_names"]]
                if version == "v3":
                    self.assertNotIn(IAM_V4_CALLBACK_PATH, paths)
                    self.assertFalse(targets)
                    continue
                op = paths[IAM_V4_CALLBACK_PATH]["post"]
                self.assertEqual(op["operationId"], "iam_resource_callback_v4")
                resource = op["x-bk-apigateway-resource"]
                self.assertFalse(resource["isPublic"])
                self.assertFalse(resource["allowApplyPermission"])
                self.assertEqual(
                    resource["authConfig"],
                    {"appVerifiedRequired": True, "resourcePermissionRequired": True, "userVerifiedRequired": False},
                )
                self.assertEqual(resource["backend"]["path"], "/{env.api_sub_path}iam/resource/api/v4/")
                self.assertEqual({g["bk_app_code"] for g in targets}, {"bk_iam_v4", "bk_audit"})
                self.assertTrue(all(g["grant_dimension"] == "resource" for g in targets))

    @patch("gcloud.iam_auth.model_registration._api_request")
    @override_settings(IAM_V4_SYSTEM_MANAGERS=("admin",))
    def test_new_model_uses_gateway_without_a_direct_callback(self, api):
        model, roles = load_models()
        api.side_effect = [None, {"id": settings.BK_IAM_SYSTEM_ID}] + [
            {"count": len(rows), "results": rows} for rows in (model["resource_types"], model["actions"], roles)
        ]
        ensure_switch_model("system")
        create = api.call_args_list[1]
        self.assertEqual(create.args[0].method, "POST")
        self.assertEqual(create.args[1]["callback_url"], "https://bk-sops.example.test/stage/iam/resource/api/v4/")

    @patch("gcloud.iam_auth.model_registration._api_request")
    def test_migrate_only_known_direct_callback_after_binding_checks(self, api):
        model, roles = load_models()
        current = dict(
            model["system"],
            name="remote",
            description="custom",
            managers=["alice"],
            clients=[settings.APP_CODE, "another"],
            callback_url="https://app.example.test/bk-sops/iam/resource/api/v4/",
        )
        groups = [{"count": len(rows), "results": rows} for rows in (model["resource_types"], model["actions"], roles)]
        api.side_effect = [current, *groups[:2], {"count": 1, "results": [dict(roles[0], actions=[])]}]
        with self.assertRaises(IAMV4ProtocolError):
            ensure_switch_model("system")
        self.assertEqual([call.args[0].method for call in api.call_args_list], ["GET"] * 4)
        api.reset_mock()
        api.side_effect = [current, *groups, None]
        ensure_switch_model("system")
        self.assertEqual([call.args[0].method for call in api.call_args_list], ["GET"] * 4 + ["PUT"])
        expected = dict(current, callback_url="https://bk-sops.example.test/stage/iam/resource/api/v4/")
        self.assertEqual(
            api.call_args.args[1],
            {**{k: v for k, v in expected.items() if k != "id"}, "tenant_id": "system", "system_id": current["id"]},
        )
        api.reset_mock()
        api.side_effect = [expected, *groups]
        ensure_switch_model("system")
        self.assertEqual([call.args[0].method for call in api.call_args_list], ["GET"] * 4)
