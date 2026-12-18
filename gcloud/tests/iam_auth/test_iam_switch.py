import base64
import importlib
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import RequestFactory, TestCase, override_settings
from iam.api.client import Client
from iam.exceptions import AuthAPIError
from pipeline.models import PipelineInstance, PipelineTemplate, Snapshot

from bksops_iam_migrations.models import PendingCreatorGrant
from gcloud.common_template.models import CommonTemplate
from gcloud.core.models import Project
from gcloud.iam_auth import PermissionCheck, PermissionService, get_iam_client, res_factory
from gcloud.iam_auth.api import is_allow
from gcloud.iam_auth.apply_service import ApplyService
from gcloud.iam_auth.apps import validate_settings
from gcloud.iam_auth.creator import get_task_creator_ids, local_creator_matches
from gcloud.iam_auth.exceptions import IAMPermissionDenied, IAMResourceNotFound, IAMV4ProtocolError, IAMV4Unavailable
from gcloud.iam_auth.middleware import IAMPermissionDeniedMiddleware
from gcloud.iam_auth.model_registration import ensure_switch_model
from gcloud.iam_auth.model_validation import load_models
from gcloud.iam_auth.models import Action, MultiActionRequest, Subject
from gcloud.iam_auth.resource_api_v3 import resource_callback
from gcloud.iam_auth.resource_creator_action.utils import record_creation
from gcloud.iam_auth.scope_resolver import ScopeResolver
from gcloud.iam_auth.tasks import register_grant_resource_creator_task
from gcloud.iam_auth.utils import get_common_flow_allowed_actions_for_user_and_project
from gcloud.taskflow3.models import TaskFlowInstance


def eq(field, value):
    return {"field": field, "op": "eq", "value": value}


@override_settings(
    IAM_VERSION="v3",
    IAM_SWITCH_ENABLED=True,
    ENABLE_MULTI_TENANT_MODE=False,
    IAM_V3_GATEWAY="https://example.test/bk-iam/prod",
    BK_IAM_SKIP=True,
)
class IAMSwitchTest(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="switch", creator="alice")
        self.other = Project.objects.create(name="other", creator="alice", tenant_id="other")
        self.task = TaskFlowInstance.objects.create(
            project=self.project,
            pipeline_instance=PipelineInstance.objects.create(instance_id="switch1", creator="alice"),
        )
        self.task_resource = res_factory.resources_for_task(self.task.pk, "default")[0]
        self.check = PermissionCheck("task_view", self.task_resource)
        self.query = patch.object(Client, "v2_policy_query", return_value=(True, "", None))
        self.policy = self.query.start()
        self.addCleanup(self.query.stop)

    def common(self):
        template = PipelineTemplate.objects.create(
            template_id="template",
            creator="alice",
            name="flow",
            snapshot=Snapshot.objects.create(
                md5sum="switch", data={"activities": {}, "gateways": {}, "flows": {}, "events": {}, "constants": {}}
            ),
        )
        return CommonTemplate.objects.create(pipeline_template=template)

    def test_v3_v4_v3_no_stale_creator_grant_or_dummy_iam(self):
        with patch("gcloud.iam_auth.service.IAMV4Client") as v4:
            self.assertFalse(PermissionService().is_allowed("alice", "default", self.check))
            self.assertFalse(local_creator_matches("alice", "alice"))
            self.assertFalse(get_task_creator_ids("alice", "default", [self.task.pk]))
            v4.assert_not_called()
            with override_settings(IAM_VERSION="v4"):
                self.assertTrue(PermissionService().is_allowed("alice", "default", self.check))
                self.assertTrue(local_creator_matches("alice", "alice"))
                v4.return_value.direct_auth.assert_not_called()
            self.assertFalse(PermissionService().is_allowed("alice", "default", self.check))
            self.assertEqual(self.policy.call_count, 2)

    def test_v3_failure_does_not_allow_or_call_v4(self):
        self.policy.return_value = (False, "unavailable", None)
        with patch("gcloud.iam_auth.service.IAMV4Client") as v4:
            with self.assertRaises(AuthAPIError) as failure:
                PermissionService().is_allowed("alice", "default", self.check)
            v4.assert_not_called()
        response = IAMPermissionDeniedMiddleware(lambda request: None).process_exception(
            RequestFactory().get("/"), failure.exception
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(json.loads(response.content)["code"], "IAM_V3_UNAVAILABLE")

    def test_v3_creator_still_needs_iam_for_flow_create(self):
        from gcloud.core.apis.drf.viewsets.taskflow import TaskFlowInstancePermission
        from gcloud.tasktmpl3.models import TaskTemplate

        flow = TaskTemplate.objects.create(project=self.project, pipeline_template=self.common().pipeline_template)
        request = SimpleNamespace(
            user=SimpleNamespace(username="alice", tenant_id="default"),
            query_params={},
            data={"template": flow.id, "project": self.project.id, "template_source": "project"},
        )
        with patch.object(
            TaskFlowInstancePermission, "iam_auth_check", side_effect=IAMPermissionDenied([self.check])
        ) as check:
            with self.assertRaises(IAMPermissionDenied):
                TaskFlowInstancePermission().has_permission(request, SimpleNamespace(action="create"))
            self.assertEqual(check.call_args.kwargs["action"], "flow_create_task")

    @patch.object(Client, "grant_resource_creator_actions")
    def test_rollback_does_not_regrant_deleted_resource(self, grant):
        with override_settings(IAM_VERSION="v4"):
            obj = self.common()
            record_creation(obj, "common_flow")
            CommonTemplate.objects.filter(pk=obj.pk).update(is_deleted=True)
        self.assertEqual(PendingCreatorGrant.objects.count(), 1)
        call_command("prepare_iam_switch", apply=True)
        grant.assert_not_called()
        self.assertFalse(PendingCreatorGrant.objects.exists())

    def test_v3_real_sdk_combined_policy_point_batch_and_queryset(self):
        self.policy.return_value = (
            True,
            "",
            {
                "op": "AND",
                "content": [
                    {"op": "starts_with", "field": "task._bk_iam_path_", "value": f"/project,{self.project.pk}/"},
                    {"op": "OR", "content": [eq("task.iam_resource_owner", "alice"), eq("task.type", "common_func")]},
                ],
            },
        )
        denied = TaskFlowInstance.objects.create(
            project=self.project,
            pipeline_instance=PipelineInstance.objects.create(instance_id="switch2", creator="bob"),
        )
        foreign = TaskFlowInstance.objects.create(
            project=self.other,
            pipeline_instance=PipelineInstance.objects.create(instance_id="switch3", creator="alice"),
        )
        resources = res_factory.resources_list_for_tasks([self.task.id, denied.id], "default")
        self.assertTrue(PermissionService().is_allowed("alice", "default", self.check))
        request = MultiActionRequest(settings.BK_IAM_SYSTEM_ID, Subject("user", "alice"), [Action("task_view")])
        matrix = get_iam_client("default").batch_resource_multi_actions_allowed(request, resources)
        self.assertEqual(matrix, {str(self.task.id): {"task_view": True}, str(denied.id): {"task_view": False}})
        scope = ScopeResolver().authorized_scope("alice", "default", "task_view", project_id=self.project.id)
        self.assertEqual(scope.ids("task"), {str(self.task.id)})
        self.assertFalse(scope.contains("task", foreign.id))
        with self.assertRaises(IAMResourceNotFound):
            PermissionService().is_allowed("alice", "other", self.check)

    def test_v3_common_creation_checks_the_pair_in_one_policy(self):
        obj = self.common()
        project = res_factory.resources_for_project(self.project.pk, "default")[0]
        flow = res_factory.resources_for_common_flow(obj.pk, "default")[0]
        for action, paired in (
            ("common_flow_create_task", "project_common_create_task"),
            ("common_flow_create_periodic_task", "project_common_create_periodic"),
        ):
            checks = [PermissionCheck(action, flow), PermissionCheck(paired, project)]
            for allowed in (True, False):
                self.policy.return_value = (
                    True,
                    "",
                    {
                        "op": "OR",
                        "content": [
                            {
                                "op": "AND",
                                "content": [
                                    eq("common_flow.id", flow.id),
                                    eq("project.id", project.id if allowed else "0"),
                                ],
                            },
                            {"op": "AND", "content": [eq("common_flow.id", "0"), eq("project.id", project.id)]},
                        ],
                    },
                )
                self.policy.reset_mock()
                if allowed:
                    PermissionService().require_all("alice", "default", checks)
                else:
                    with self.assertRaises(IAMPermissionDenied):
                        PermissionService().require_all("alice", "default", checks)
                self.policy.assert_called_once()
                payload = self.policy.call_args.args[1]
                self.assertEqual(payload["action"]["id"], action)
                self.assertEqual([r["type"] for r in payload["resources"]], ["common_flow", "project"])
                self.assertFalse(PermissionService().is_allowed("alice", "default", checks[1]))
                request = RequestFactory().post(
                    "/",
                    {
                        "action": action,
                        "resources": [{"type": "project", "id": project.id}, {"type": "common_flow", "id": flow.id}],
                    },
                    content_type="application/json",
                )
                request.user = SimpleNamespace(username="alice", tenant_id="default")
                self.assertEqual(json.loads(is_allow(request).content)["data"]["is_allow"], allowed)
                with patch("iam.IAM.is_allowed", return_value=True):
                    rows = get_common_flow_allowed_actions_for_user_and_project(
                        "alice", [action], [obj.id], project.id, "default"
                    )
                self.assertEqual(rows[flow.id][action], allowed)
                self.assertEqual(rows[flow.id][paired], allowed)
            with patch.object(Client, "get_apply_url", return_value=(True, "", "https://iam.test")) as apply:
                self.assertEqual(ApplyService().generate_url("default", checks), "https://iam.test")
                actions = apply.call_args.args[0]["actions"]
                self.assertEqual([a["id"] for a in actions], [action])
                self.assertEqual([r["type"] for r in actions[0]["related_resource_types"]], ["common_flow", "project"])

    def test_function_view_and_apply(self):
        with self.assertRaises(IAMPermissionDenied):
            ScopeResolver().require_legacy_function_view("alice", "default")
        self.assertEqual(self.policy.call_args.args[1]["action"]["id"], "function_view")
        with patch.object(Client, "get_apply_url", return_value=(True, "", "https://iam.test")) as apply:
            ApplyService().generate_url("default", [PermissionCheck("function_task_view")])
            self.assertEqual(apply.call_args.args[0]["actions"][0]["id"], "function_view")

    @override_settings(IAM_VERSION="v4")
    def test_v4_outage_never_calls_v3(self):
        client = Mock()
        client.direct_auth.side_effect = IAMV4Unavailable()
        with self.assertRaises(IAMV4Unavailable):
            PermissionService(client).is_allowed("bob", "default", self.check)
        self.policy.assert_not_called()

    def test_configuration_and_migrations(self):
        validate_settings()
        with override_settings(IAM_VERSION="unknown"), self.assertRaises(ImproperlyConfigured):
            validate_settings()
        with override_settings(ENABLE_MULTI_TENANT_MODE=True), self.assertRaises(ImproperlyConfigured):
            validate_settings()
        for name in (
            "0016_bk_sops_iam_v4_model",
            "0017_retry_bk_sops_iam_v4_model",
            "0018_sync_bk_sops_iam_v4_roles",
            "0019_sync_bk_sops_iam_v4_role_metadata",
        ):
            module = importlib.import_module("bksops_iam_migrations.migrations." + name)
            with override_settings(BK_IAM_SKIP=False), patch("gcloud.iam_auth.model_registration._api_request") as api:
                module.forward_func(None, None)
                api.assert_not_called()
        with self.assertRaises(CommandError):
            call_command("register_iam_v4_model", tenant_id="system")

    @override_settings(IAM_VERSION="v4", BK_IAM_SKIP=False)
    @patch("gcloud.iam_auth.model_registration._api_request")
    def test_explicit_v4_preserves_imported_model_and_handles_missing_system(self, api):
        model, roles = load_models()
        api.side_effect = [{"id": settings.BK_IAM_SYSTEM_ID}] + [
            {"count": len(items), "results": items} for items in (model["resource_types"], model["actions"], roles)
        ]
        call_command("prepare_iam_switch", apply=True)
        self.assertEqual([c.args[0].method for c in api.call_args_list], ["GET"] * 4)
        api.side_effect = [None]
        with patch("gcloud.iam_auth.model_registration.register_base_model") as register:
            ensure_switch_model("system")
            register.assert_called_once_with("system")
        api.side_effect = [{"id": settings.BK_IAM_SYSTEM_ID}, {"count": 0, "results": []}]
        with self.assertRaises(IAMV4ProtocolError):
            ensure_switch_model("system")

    @patch.object(Client, "grant_resource_creator_actions")
    def test_record_retry_and_repeated_switch(self, grant):
        with override_settings(IAM_VERSION="v4"):
            obj = self.common()
            record_creation(obj, "common_flow")
            call_command("prepare_iam_switch", apply=True)
            grant.assert_not_called()
            self.assertEqual(PendingCreatorGrant.objects.count(), 1)
        call_command("prepare_iam_switch")
        grant.assert_not_called()
        grant.return_value = (False, "failed")
        with self.assertRaises(CommandError):
            call_command("prepare_iam_switch", apply=True)
        self.assertTrue(PendingCreatorGrant.objects.exists())
        grant.return_value = (True, "")
        call_command("prepare_iam_switch", apply=True)
        self.assertFalse(PendingCreatorGrant.objects.exists())
        self.assertEqual(grant.call_args.args[0]["creator"], "alice")
        call_command("prepare_iam_switch", apply=True)
        self.assertEqual(grant.call_count, 2)

    @patch.object(Client, "grant_resource_creator_action_attributes", return_value=(True, ""))
    def test_queued_v3_grant_ignored_in_v4(self, grant):
        with override_settings(IAM_VERSION="v4"):
            register_grant_resource_creator_task("alice", "default")
            grant.assert_not_called()
        register_grant_resource_creator_task("alice", "default")
        self.assertEqual([c.args[0]["type"] for c in grant.call_args_list], ["task", "clocked_task"])

    @patch.object(Client, "get_token", return_value=(True, "", "test-only"))
    def test_v3_callback(self, token):
        request = RequestFactory().post(
            "/",
            {"type": "project", "method": "list_instance", "page": {"limit": 20, "offset": 0}},
            content_type="application/json",
        )
        self.assertEqual(json.loads(resource_callback(request).content)["code"], 401)
        token.assert_not_called()
        request.META["HTTP_AUTHORIZATION"] = "Basic " + base64.b64encode(b"bk_iam:test-only").decode()
        data = json.loads(resource_callback(request).content)
        self.assertEqual(data["code"], 0, data)
        ids = {r["id"] for r in data["data"]["results"]}
        self.assertIn(str(self.project.id), ids)
        self.assertNotIn(str(self.other.id), ids)

        request = RequestFactory().post(
            "/",
            {"type": "task", "method": "fetch_instance_info", "filter": {"ids": [str(self.task.id)]}},
            content_type="application/json",
            HTTP_AUTHORIZATION=request.META["HTTP_AUTHORIZATION"],
        )
        data = json.loads(resource_callback(request).content)
        self.assertEqual(data["code"], 0, data)
        self.assertEqual(data["data"][0]["_bk_iam_approver_"], "alice")
        request.META["HTTP_X_BK_TENANT_ID"] = "other"
        self.assertEqual(json.loads(resource_callback(request).content)["code"], 400)
