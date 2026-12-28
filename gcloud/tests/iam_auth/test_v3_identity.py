from types import SimpleNamespace

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings
from iam.api.client import Client

from config.iam import resolve_iam_identity
from gcloud.iam_auth.apps import validate_settings
from gcloud.iam_auth.v3 import _make_client, client_for, request_for


class IAMIdentityTest(SimpleTestCase):
    def test_system_and_caller_can_be_overridden_independently(self):
        system = {"BKAPP_BK_IAM_SYSTEM_ID": "existing"}
        caller = {"BKAPP_SOPS_IAM_APP_CODE": "caller", "BKAPP_SOPS_IAM_APP_SECRET_KEY": "caller-key"}
        for env, expected in (
            ({}, ("app", "app", "key")),
            (system, ("existing", "app", "key")),
            (caller, ("app", "caller", "caller-key")),
            ({**system, **caller}, ("existing", "caller", "caller-key")),
        ):
            self.assertEqual(resolve_iam_identity("v3", "app", "key", env), expected)
            self.assertEqual(resolve_iam_identity("v4", "app", "key", env), ("app", "app", "key"))

    def test_incomplete_caller_never_mixes_credentials(self):
        for env in (
            {"BKAPP_SOPS_IAM_APP_CODE": "caller"},
            {"BKAPP_SOPS_IAM_APP_SECRET_KEY": "caller-key"},
            {"BKAPP_SOPS_IAM_APP_CODE": "caller", "BKAPP_SOPS_IAM_APP_SECRET_KEY": " "},
            {"BKAPP_SOPS_IAM_APP_CODE": "", "BKAPP_SOPS_IAM_APP_SECRET_KEY": "caller-key"},
        ):
            with self.assertRaises(ImproperlyConfigured) as error:
                resolve_iam_identity("v3", "app", "key", env)
            self.assertNotIn("caller-key", str(error.exception))
            self.assertEqual(resolve_iam_identity("v4", "app", "key", env), ("app", "app", "key"))

    @override_settings(
        IAM_VERSION="v3",
        IAM_V3_APP_CODE="caller",
        IAM_V3_APP_SECRET="caller-key",
        BK_IAM_SYSTEM_ID="existing",
        IAM_V3_INNER_HOST="https://iam.example.test",
        BK_PAAS_ESB_HOST="https://esb.example.test",
    )
    def test_v3_sdk_identity_across_transports(self):
        gateway = "https://gateway.example.test/prod"
        for multi, url in ((False, ""), (False, gateway), (True, gateway)):
            with self.subTest(multi=multi, url=url), override_settings(
                ENABLE_MULTI_TENANT_MODE=multi, IAM_V3_GATEWAY=url
            ):
                validate_settings()
                tenant = "tenant-a" if multi else "default"
                for client in (client_for(tenant)._client, _make_client(tenant, Client)):
                    self.assertEqual((client._app_code, client._app_secret), ("caller", "caller-key"))
                with override_settings(BK_IAM_SYSTEM_ID=" "), self.assertRaises(ImproperlyConfigured):
                    validate_settings()
        resource = SimpleNamespace(type="project", id=42, attribute={})
        request = request_for("alice", "project_view", [resource])
        self.assertEqual(request.system, "existing")
        self.assertEqual(request.resources[0].system, "existing")
