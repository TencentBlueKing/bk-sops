import copy
import importlib
import json
from unittest import mock

from django.conf import settings
from django.core.management.base import CommandError
from django.db import migrations
from django.test import SimpleTestCase, override_settings
from requests import Response

from gcloud.iam_auth.api_v4.resources import (
    BatchCreateActionResource,
    BatchCreateResourceTypeResource,
    BatchCreateRoleResource,
    CreateSystemResource,
    ListActionResource,
    ListResourceTypeResource,
    ListRoleResource,
    RetrieveSystemResource,
    UpdateRoleResource,
    UpdateSystemResource,
)
from gcloud.iam_auth.conf import ACTION_RESOURCE_TYPES
from gcloud.iam_auth.exceptions import IAMV4ProtocolError, IAMV4Unavailable
from gcloud.iam_auth.management.commands import register_iam_v4_model as model_command
from gcloud.iam_auth.management.commands import register_iam_v4_roles as role_command
from gcloud.iam_auth.model_registration import (
    _sync_system,
    ensure_switch_model,
    register_base_model,
    validate_created_ids,
)
from gcloud.iam_auth.model_validation import load_models, validate_models


@override_settings(BK_API_URL_TMPL="https://{api_name}.example.test")
class BaseModelRegistrationContractTest(SimpleTestCase):
    def setUp(self):
        self.model, self.roles = load_models()

    @staticmethod
    def system_response(status, body):
        response = Response()
        response.status_code = status
        response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return response

    def model_pages(self):
        return [
            {"count": len(rows), "results": rows}
            for rows in (self.model["resource_types"], self.model["actions"], self.roles)
        ]

    @mock.patch("gcloud.iam_auth.model_registration._api_request")
    def test_switch_syncs_only_callback_once(self, api):
        expected = self.model["system"]["callback_url"]
        for old_url, managers in (("https://old.example.test/", ["owner"]), ("", None)):
            with self.subTest(old_url=old_url):
                api.reset_mock()
                current = dict(
                    self.model["system"],
                    name="Imported",
                    description="Keep me",
                    clients=[settings.APP_CODE, "another-client"],
                    callback_url=old_url,
                )
                current.pop("managers", None)
                if managers is not None:
                    current["managers"] = managers
                updated = dict(current, callback_url=expected)
                api.side_effect = [current, *self.model_pages(), None, updated, *self.model_pages()]

                ensure_switch_model("tenant-a")
                ensure_switch_model("tenant-a")

                self.assertEqual([c.args[0].method for c in api.call_args_list], ["GET"] * 4 + ["PUT"] + ["GET"] * 4)
                resource, payload = api.call_args_list[4].args
                self.assertIsInstance(resource, UpdateSystemResource)
                expected_payload = dict(updated, tenant_id="tenant-a")
                expected_payload["system_id"] = expected_payload.pop("id")
                self.assertEqual(payload, expected_payload)

    @mock.patch("gcloud.iam_auth.model_registration._api_request")
    def test_switch_stops_when_callback_update_fails(self, api):
        current = dict(self.model["system"], callback_url="https://old.example.test/")
        api.side_effect = [current, *self.model_pages(), IAMV4Unavailable("update failed")]
        with self.assertRaises(IAMV4Unavailable):
            ensure_switch_model("tenant-a")
        self.assertIsInstance(api.call_args.args[0], UpdateSystemResource)

    @override_settings(BK_IAM_V4_API_URL="https://iam.example.test/stage")
    @mock.patch("requests.sessions.Session.send")
    def test_invalid_system_lookup_never_writes(self, send):
        cases = [
            (404, b"<html>Not Found</html>"),
            (404, {"code": 404, "message": "route not found"}),
            (404, {"error": {"code": "ROUTE_NOT_FOUND", "message": "route missing"}}),
            (404, {"error": {"code": "NOT_FOUND"}}),
            (404, {"error": {"message": "missing code"}}),
            (403, {"error": {"code": "DENIED", "message": "denied"}}),
            (204, b""),
            (200, {"data": None}),
        ]
        for status, body in cases:
            with self.subTest(status=status, body=body):
                send.reset_mock()
                send.return_value = self.system_response(status, body)
                with self.assertRaises((IAMV4ProtocolError, IAMV4Unavailable)):
                    ensure_switch_model("tenant-a")
                self.assertEqual([call.args[0].method for call in send.call_args_list], ["GET"])

    @override_settings(BK_IAM_V4_API_URL="https://iam.example.test/stage", IAM_V4_SYSTEM_MANAGERS=("admin",))
    @mock.patch("requests.sessions.Session.send")
    def test_iam_not_found_allows_initial_creation(self, send):
        model, _ = load_models()
        send.side_effect = [
            self.system_response(404, {"error": {"code": "NOT_FOUND", "message": "system not found"}}),
            self.system_response(201, {"data": model["system"]}),
        ]
        self.assertEqual(_sync_system("tenant-a", model["system"]), "created")
        self.assertEqual([call.args[0].method for call in send.call_args_list], ["GET", "POST"])

    def test_gateway_model_contains_only_v4_contract_objects(self):
        self.assertEqual(set(self.model), {"system", "resource_types", "actions"})
        self.assertEqual(len(self.model["resource_types"]), 7)
        self.assertEqual(len(self.model["actions"]), 42)
        serialized = repr(self.model)
        for v3_field in (
            "operations",
            "instance_selection",
            "action_group",
            "provider_config",
            "related_resource_types",
        ):
            self.assertNotIn(v3_field, serialized)

    @override_settings(BK_API_URL_TMPL="https://example.test/base/{api_name}/", BK_APIGW_STAGE_NAME="prod")
    def test_system_and_callback_contract_match_current_application(self):
        model, _ = load_models()
        system = model["system"]
        self.assertEqual(system["id"], settings.BK_IAM_SYSTEM_ID)
        self.assertIn(settings.APP_CODE, system["clients"])
        self.assertEqual(system["callback_url"], "https://example.test/base/bk-sops/prod/iam/resource/api/v4/")

    @override_settings(IAM_V4_SYSTEM_MANAGERS=())
    def test_empty_manager_configuration_is_omitted_from_model(self):
        model, _ = load_models()
        self.assertNotIn("managers", model["system"])

    def test_resource_ancestors_and_action_bindings_are_exact(self):
        resources = {item["id"]: item for item in self.model["resource_types"]}
        expected = {
            "project": [],
            "flow": ["project"],
            "task": ["project"],
            "common_flow": [],
            "mini_app": ["project"],
            "periodic_task": ["project"],
            "clocked_task": ["project"],
        }
        self.assertEqual({key: value["ancestors"] for key, value in resources.items()}, expected)
        actions = {item["id"]: item for item in self.model["actions"]}
        self.assertEqual(set(actions), set(ACTION_RESOURCE_TYPES))
        for action_id, resource_type in ACTION_RESOURCE_TYPES.items():
            self.assertEqual(actions[action_id]["resource_type_id"], resource_type or "")

    def test_model_validation_rejects_v3_only_fields(self):
        broken = copy.deepcopy(self.model)
        broken["resource_types"][0]["provider_config"] = {"path": "/iam/resource/api/v4/"}
        with self.assertRaisesRegex(IAMV4ProtocolError, "outside the IAM V4 gateway contract"):
            validate_models(broken, self.roles)

    @mock.patch("gcloud.iam_auth.model_registration._api_request")
    def test_registration_calls_gateway_in_dependency_order(self, api_request):
        def response(resource, payload, *args, **kwargs):
            if isinstance(resource, RetrieveSystemResource):
                return None
            if isinstance(resource, CreateSystemResource):
                return {"id": settings.BK_IAM_SYSTEM_ID}
            if isinstance(resource, (ListResourceTypeResource, ListActionResource, ListRoleResource)):
                return {"count": 0, "results": []}
            if isinstance(resource, BatchCreateResourceTypeResource):
                key = "resource_types"
            elif isinstance(resource, BatchCreateActionResource):
                key = "actions"
            else:
                key = "roles"
            return [item["id"] for item in reversed(payload[key])]

        api_request.side_effect = response
        self.assertEqual(
            register_base_model("tenant-a"),
            {"systems": 1, "system_status": "created", "resources": 7, "actions": 42, "roles": 9},
        )
        self.assertEqual(
            [type(call.args[0]) for call in api_request.call_args_list],
            [
                RetrieveSystemResource,
                CreateSystemResource,
                ListResourceTypeResource,
                BatchCreateResourceTypeResource,
                ListActionResource,
                BatchCreateActionResource,
                ListRoleResource,
                BatchCreateRoleResource,
            ],
        )
        for call in api_request.call_args_list:
            self.assertEqual(call.args[1]["tenant_id"], "tenant-a")

    def test_created_id_validation_rejects_invalid_results(self):
        for value in (["one"], ["one", "one"], [{"id": "one"}]):
            with self.subTest(value=value), self.assertRaises(IAMV4ProtocolError):
                validate_created_ids(value, ["one", "two"], "action")

    @mock.patch("gcloud.iam_auth.model_registration._api_request")
    def test_registration_is_a_read_only_noop_when_remote_model_matches(self, api_request):
        api_request.side_effect = [
            self.model["system"],
            {"count": 7, "results": self.model["resource_types"]},
            {"count": 42, "results": self.model["actions"]},
            {"count": 9, "results": self.roles},
        ]
        result = register_base_model("tenant-a")
        self.assertEqual(result["system_status"], "unchanged")
        self.assertEqual(api_request.call_count, 4)
        self.assertTrue(all(call.args[0].method == "GET" for call in api_request.call_args_list))

    @mock.patch("gcloud.iam_auth.model_registration._api_request")
    def test_empty_manager_configuration_does_not_clear_remote_managers(self, api_request):
        desired = dict(self.model["system"])
        desired.pop("managers", None)
        current = dict(desired, managers=["remote-admin"])
        api_request.return_value = current

        self.assertEqual(_sync_system("tenant-a", desired), "unchanged")
        api_request.assert_called_once()

    @override_settings(
        BK_IAM_V4_API_URL="https://iam-v4.example.test",
        BK_APP_CODE="sops-app",
        BK_APP_SECRET="test-secret",
        IAM_V4_TENANT_HEADER="X-Bk-Tenant-Id",
    )
    @mock.patch("requests.sessions.Session.request")
    def test_system_update_sends_put_with_metadata_and_optional_managers(self, request):
        for managers in (None, ["new-admin"]):
            with self.subTest(managers=managers):
                desired = dict(self.model["system"])
                desired.pop("managers", None)
                expected_body = {key: desired[key] for key in ("name", "description", "clients", "callback_url")}
                if managers:
                    desired["managers"] = expected_body["managers"] = managers
                current = dict(desired, callback_url="https://old.example.test/", managers=["remote-admin"])
                after_update = dict(current, **expected_body)
                request.reset_mock()
                request.side_effect = [
                    mock.Mock(status_code=200, headers={}, **{"json.return_value": {"data": current}}),
                    mock.Mock(status_code=204, headers={}),
                    mock.Mock(status_code=200, headers={}, **{"json.return_value": {"data": after_update}}),
                ]

                self.assertEqual(_sync_system("tenant-a", desired), "updated")
                self.assertEqual(_sync_system("tenant-a", desired), "unchanged")
                self.assertEqual(request.call_count, 3)
                update = request.call_args_list[1].kwargs
                self.assertEqual(update["method"], "PUT")
                self.assertEqual(
                    update["url"], f"https://iam-v4.example.test/api/v1/open/rbac/model/systems/{desired['id']}/"
                )
                self.assertEqual(update["headers"]["X-Bk-Tenant-Id"], "tenant-a")
                self.assertEqual(update["json"], expected_body)

    @mock.patch("gcloud.iam_auth.model_registration._api_request", return_value=None)
    def test_system_creation_requires_non_empty_managers(self, api_request):
        desired = dict(self.model["system"])
        desired.pop("managers", None)

        with self.assertRaisesRegex(IAMV4ProtocolError, "system managers are required"):
            _sync_system("tenant-a", desired)
        api_request.assert_called_once()

    @mock.patch("gcloud.iam_auth.model_registration._api_request")
    def test_registration_creates_only_missing_roles_and_updates_role_metadata(self, api_request):
        remote_roles = copy.deepcopy(self.roles[:-1])
        remote_roles[0]["name"] = "old name"
        api_request.side_effect = [
            self.model["system"],
            {"count": 7, "results": self.model["resource_types"]},
            {"count": 42, "results": self.model["actions"]},
            {"count": len(remote_roles), "results": remote_roles},
            [self.roles[-1]["id"]],
            None,
        ]

        register_base_model("tenant-a")

        create_resource, create_payload = api_request.call_args_list[4].args
        self.assertIsInstance(create_resource, BatchCreateRoleResource)
        self.assertEqual(create_payload["roles"], [self.roles[-1]])
        update_resource, update_payload = api_request.call_args_list[5].args
        self.assertIsInstance(update_resource, UpdateRoleResource)
        self.assertEqual(update_payload["role_id"], self.roles[0]["id"])
        self.assertEqual(update_payload["name"], self.roles[0]["name"])

    @mock.patch("gcloud.iam_auth.model_registration._api_request")
    def test_registration_rejects_existing_role_action_drift(self, api_request):
        remote_roles = copy.deepcopy(self.roles)
        remote_roles[0]["actions"] = remote_roles[0]["actions"][1:]
        api_request.side_effect = [
            self.model["system"],
            {"count": 7, "results": self.model["resource_types"]},
            {"count": 42, "results": self.model["actions"]},
            {"count": 9, "results": remote_roles},
        ]
        with self.assertRaisesRegex(IAMV4ProtocolError, "role actions cannot be updated"):
            register_base_model("tenant-a")

    @mock.patch("gcloud.iam_auth.model_registration._api_request")
    def test_registration_rejects_existing_action_binding_drift(self, api_request):
        remote_actions = copy.deepcopy(self.model["actions"])
        remote_actions[0]["resource_type_id"] = "project"
        api_request.side_effect = [
            self.model["system"],
            {"count": 7, "results": self.model["resource_types"]},
            {"count": 42, "results": remote_actions},
        ]
        with self.assertRaisesRegex(IAMV4ProtocolError, "resource_type_id cannot be updated"):
            register_base_model("tenant-a")


@override_settings(BK_API_URL_TMPL="https://{api_name}.example.test")
@override_settings(IAM_VERSION="v4")
class MigrationAndRegistrationCommandTest(SimpleTestCase):
    def test_migrations_do_not_write_to_iam(self):
        migration_names = [
            "0001_initial",
            "0002_bk_sops_202007091136",
            "0003_bk_sops_202007221549",
            "0004_bk_sops_202008051941",
            "0005_bk_sops_202012081507",
            "0006_bk_sops_202106171007",
            "0007_bk_sops_202109011700",
            "0008_bk_sops_202109261155",
            "0009_bk_sops_202109261155",
            "0010_bk_sops_202109261155",
            "0011_bk_sops_202109261155",
            "0012_bk_sops_202111251154",
            "0013_bk_sops_202203010917",
            "0014_bk_sops_202209211105",
            "0015_bk_sops_202212122120",
            "0016_bk_sops_iam_v4_model",
            "0017_retry_bk_sops_iam_v4_model",
            "0018_sync_bk_sops_iam_v4_roles",
            "0019_sync_bk_sops_iam_v4_role_metadata",
        ]
        for migration_name in migration_names:
            with self.subTest(migration=migration_name):
                migration = importlib.import_module("bksops_iam_migrations.migrations.{}".format(migration_name))
                self.assertFalse(hasattr(migration, "IAMMigrator"))
                self.assertIs(migration.Migration.operations[0].code, migrations.RunPython.noop)

    @mock.patch.object(model_command, "register_base_model")
    def test_model_dry_run_validates_without_writing_iam(self, registrar):
        model_command.Command().handle(tenant_id="system", dry_run=True)
        registrar.assert_not_called()

    @mock.patch.object(role_command, "register_roles")
    def test_role_dry_run_validates_without_writing_iam(self, registrar):
        role_command.Command().handle(tenant_id="system", dry_run=True)
        registrar.assert_not_called()

    @mock.patch.object(role_command, "register_roles")
    def test_role_registration_uses_idempotent_role_synchronizer(self, registrar):
        role_command.Command().handle(tenant_id="tenant-a", dry_run=False)
        registrar.assert_called_once_with("tenant-a")

    @mock.patch.object(role_command, "register_roles", side_effect=IAMV4Unavailable())
    def test_role_registration_maps_iam_unavailable_to_command_error(self, unused):
        with self.assertRaises(CommandError):
            role_command.Command().handle(tenant_id="tenant-a", dry_run=False)
