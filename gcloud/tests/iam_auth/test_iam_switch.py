import base64
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import RequestFactory, TestCase, override_settings
from iam.api.client import Client
from iam.exceptions import AuthAPIError
from pipeline.models import PipelineInstance, PipelineTemplate, Snapshot
from requests.exceptions import Timeout

from gcloud.common_template.models import CommonTemplate
from gcloud.core.models import Project
from gcloud.iam_auth import PermissionCheck, PermissionService, get_iam_client, res_factory
from gcloud.iam_auth.api import _has_common_flow_management_permission, apply_perms_url, is_allow
from gcloud.iam_auth.apply_service import ApplyService
from gcloud.iam_auth.apps import validate_settings
from gcloud.iam_auth.conf import COMMON_FLOW_ACTIONS, TASK_ACTIONS
from gcloud.iam_auth.creator import get_task_creator_ids, local_creator_matches
from gcloud.iam_auth.exceptions import IAMPermissionDenied, IAMResourceNotFound, IAMV4ProtocolError, IAMV4Unavailable
from gcloud.iam_auth.middleware import IAMPermissionDeniedMiddleware
from gcloud.iam_auth.model_registration import ensure_switch_model
from gcloud.iam_auth.model_validation import load_models
from gcloud.iam_auth.models import Action, MultiActionRequest, Subject
from gcloud.iam_auth.policies import require_task_status
from gcloud.iam_auth.resource_api_v3 import resource_callback
from gcloud.iam_auth.scope_resolver import ScopeResolver
from gcloud.iam_auth.tasks import register_grant_resource_creator_task
from gcloud.iam_auth.utils import (
    get_common_flow_allowed_actions_for_user,
    get_common_flow_allowed_actions_for_user_and_project,
)
from gcloud.iam_auth.v3 import client_for
from gcloud.taskflow3.models import TaskFlowInstance


def eq(field, value):
    return {"field": field, "op": "eq", "value": value}


@override_settings(
    IAM_VERSION="v3",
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
        with patch("gcloud.iam_auth.v4.IAMV4Client") as v4:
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
        with patch("gcloud.iam_auth.v4.IAMV4Client") as v4:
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

    @patch.object(Client, "v2_policy_query_by_actions")
    def test_v3_task_matrix_fetches_once_and_denies_missing_policies(self, query):
        other = TaskFlowInstance.objects.create(
            project=self.project,
            pipeline_instance=PipelineInstance.objects.create(instance_id="switch2", creator="bob"),
        )
        tasks = [self.task_resource, res_factory.resources_for_task(other.pk, "default")[0]]
        query.return_value = (
            True,
            "",
            [
                {"action": {"id": "task_view"}, "condition": eq("task.iam_resource_owner", "alice")},
                {"action": {"id": "task_edit"}, "condition": None},
            ],
        )
        service = PermissionService()
        matrix = service.allowed_resource_actions("alice", "default", TASK_ACTIONS, tasks)
        query.assert_called_once()
        payload = query.call_args.args[1]
        self.assertEqual(payload["actions"], [{"id": a} for a in TASK_ACTIONS])
        self.assertEqual(payload["resources"], [])
        denied = dict.fromkeys(TASK_ACTIONS, False)
        self.assertEqual(matrix, {tasks[0].id: dict(denied, task_view=True), tasks[1].id: denied})
        self.policy.assert_not_called()
        query.reset_mock()
        self.assertEqual(service.allowed_actions("alice", "default", TASK_ACTIONS, tasks[0]), matrix[tasks[0].id])
        query.assert_called_once()
        self.assertEqual(query.call_args.args[1]["resources"][0]["id"], tasks[0].id)
        query.return_value = (True, "", [])
        self.assertEqual(
            service.allowed_resource_actions("alice", "default", TASK_ACTIONS, tasks[:1]), {tasks[0].id: denied}
        )
        query.return_value = (False, "unavailable", None)
        with self.assertRaises(IAMV4Unavailable):
            service.allowed_resource_actions("alice", "default", TASK_ACTIONS, tasks)

    @patch.object(Client, "v2_policy_query_by_actions")
    def test_v3_common_flow_list_hints_do_not_authorize_incomplete_pairs(self, query):
        flow = self.common()
        actions = ["common_flow_create_task", "common_flow_create_periodic_task"]
        query.return_value = (
            True,
            "",
            [{"action": {"id": a}, "condition": {"op": "any", "field": "", "value": ""}} for a in COMMON_FLOW_ACTIONS],
        )
        for project, requested in ((None, COMMON_FLOW_ACTIONS), (self.project.pk, actions)):
            rows = get_common_flow_allowed_actions_for_user("alice", requested, [flow.pk], "default", project)
            self.assertEqual(rows, {str(flow.pk): dict.fromkeys(requested, True)})
        self.assertEqual(
            get_common_flow_allowed_actions_for_user("alice", actions, [flow.pk], "default", self.other.pk), {}
        )
        resource = res_factory.resources_for_common_flow(flow.pk, "default")[0]
        rows = PermissionService().allowed_resource_actions("alice", "default", actions, [resource])
        self.assertEqual(rows, {resource.id: dict.fromkeys(actions, False)})
        self.assertEqual(query.call_count, 2)
        self.policy.assert_not_called()
        negative = {"op": "not_eq", "field": "project.id", "value": "0"}
        query.return_value = (
            True,
            "",
            [
                {"action": {"id": actions[0]}, "condition": negative},
                {
                    "action": {"id": actions[1]},
                    "condition": {"op": "OR", "content": [negative, eq("common_flow.id", resource.id)]},
                },
            ],
        )
        rows = get_common_flow_allowed_actions_for_user("alice", actions, [flow.pk], "default")
        self.assertEqual(rows[resource.id], {actions[0]: False, actions[1]: True})

    @override_settings(IAM_VERSION="v4")
    @patch("gcloud.iam_auth.v4.IAMV4Client")
    def test_v4_common_flow_list_without_project_scope_checks_only_instance_actions(self, client):
        flow = self.common()
        client.return_value.direct_auth_by_resources.return_value = {str(flow.id): True}
        expected = {a: True for a in COMMON_FLOW_ACTIONS if a != "common_flow_create"}
        for project in (None, self.project.pk):
            rows = get_common_flow_allowed_actions_for_user("bob", COMMON_FLOW_ACTIONS, [flow.id], "default", project)
            self.assertEqual(rows, {str(flow.id): expected})
        self.assertEqual(client.return_value.direct_auth_by_resources.call_count, 2 * len(expected))

    @override_settings(IAM_VERSION="v4")
    @patch("gcloud.iam_auth.v4.IAMV4Client")
    def test_v4_common_template_list_requires_both_project_and_template_creation_rights(self, client):
        flow = self.common()
        client.return_value.list_authorized_resources.return_value = []
        action = "common_flow_create_task"
        for template_allowed, project_allowed, view_allowed in (
            (True, True, True),
            (False, True, True),
            (True, False, True),
            (True, True, False),
        ):
            with self.subTest(template=template_allowed, project=project_allowed, view=view_allowed):
                client.return_value.direct_auth_by_resources.return_value = {str(flow.id): template_allowed}
                client.return_value.direct_auth_by_actions.return_value = {
                    "project_common_create_task": project_allowed,
                    "project_view": view_allowed,
                }
                rows = get_common_flow_allowed_actions_for_user_and_project(
                    "bob", [action], [flow.id], self.project.pk, "default"
                )
                self.assertEqual(rows[str(flow.id)][action], template_allowed and project_allowed and view_allowed)

    @override_settings(IAM_VERSION="v4")
    @patch("gcloud.iam_auth.v4.IAMV4Client")
    def test_v4_is_allow_stops_only_after_denial(self, client):
        flow = self.common()
        client.return_value.list_authorized_resources.return_value = []
        direct = client.return_value.direct_auth
        for action in ("common_flow_create_task", "common_flow_create_periodic_task"):
            request = RequestFactory().post(
                "/",
                {
                    "action": action,
                    "resources": [{"type": "common_flow", "id": flow.id}, {"type": "project", "id": self.project.id}],
                },
                content_type="application/json",
            )
            request.user = SimpleNamespace(username="bob", tenant_id="default")
            direct.reset_mock()
            direct.side_effect = [False, IAMV4Unavailable()]
            response = is_allow(request)
            self.assertEqual(response.status_code, 200)
            self.assertFalse(json.loads(response.content)["data"]["is_allow"])
            direct.assert_called_once()
            direct.side_effect = [True, IAMV4Unavailable()]
            with self.assertRaises(IAMV4Unavailable):
                is_allow(request)

    @patch.object(Client, "v2_policy_query_by_actions")
    def test_v3_common_creation_checks_the_pair_in_one_policy(self, query):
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
                query.return_value = (True, "", [{"action": {"id": action}, "condition": self.policy.return_value[2]}])
                for project_id, expected in ((project.id, allowed), (None, False)):
                    rows = get_common_flow_allowed_actions_for_user("alice", [action], [obj.id], "default", project_id)
                    self.assertEqual(rows, {flow.id: {action: expected}})
                self.policy.reset_mock()
                query.reset_mock()
                rows = get_common_flow_allowed_actions_for_user_and_project(
                    "alice", [action], [obj.id], project.id, "default"
                )
                self.assertEqual(rows[flow.id], {action: allowed, paired: allowed})
                query.assert_called_once()
                self.policy.assert_not_called()
            with patch.object(Client, "get_apply_url", return_value=(True, "", "https://iam.test")) as apply:
                self.assertEqual(ApplyService().generate_url("default", checks), "https://iam.test")
                actions = apply.call_args.args[2]["actions"]
                self.assertEqual([a["id"] for a in actions], [action])
                self.assertEqual([r["type"] for r in actions[0]["related_resource_types"]], ["common_flow", "project"])

    @patch.object(Client, "get_apply_url", return_value=(True, "", "https://iam.test/apply"))
    def test_common_flow_denial_uses_selected_model_and_round_trips_to_v3(self, apply):
        from gcloud.iam_auth.view_interceptors.apigw.create_periodic_task import CreatePeriodicTaskInterceptor
        from gcloud.iam_auth.view_interceptors.apigw.create_task import CreateTaskInterceptor

        flow = self.common()
        request = RequestFactory().post("/", {"template_source": "common"}, content_type="application/json")
        request.user = SimpleNamespace(username="alice", tenant_id="default")
        request.project = self.project
        request.is_trust = False
        middleware = IAMPermissionDeniedMiddleware(lambda unused: None)
        for interceptor, action, paired in (
            (CreateTaskInterceptor, "common_flow_create_task", "project_common_create_task"),
            (CreatePeriodicTaskInterceptor, "common_flow_create_periodic_task", "project_common_create_periodic"),
        ):
            with self.assertRaises(IAMPermissionDenied) as denied:
                interceptor().process(request, template_id=flow.id)
            response = middleware.process_exception(request, denied.exception)
            self.assertEqual(response.status_code, 499)
            payload = json.loads(response.content)["permission"]
            self.assertEqual([a["id"] for a in payload["actions"]], [action])
            related = payload["actions"][0]["related_resource_types"]
            self.assertEqual(
                [(r["type"], r["instances"][0][-1]["id"]) for r in related],
                [("common_flow", str(flow.id)), ("project", str(self.project.id))],
            )
            retry = RequestFactory().post("/", payload, content_type="application/json")
            retry.user = request.user
            self.assertTrue(json.loads(apply_perms_url(retry).content)["result"])
            self.assertEqual(apply.call_args.args[2], payload)
            with override_settings(IAM_VERSION="v4"):
                response = middleware.process_exception(request, denied.exception)
                actions = json.loads(response.content)["permission"]["actions"]
                self.assertEqual([a["id"] for a in actions], [action, paired])

    @override_settings(IAM_VERSION="v4")
    @patch("gcloud.iam_auth.v4.IAMV4Client")
    def test_common_periodic_gateway_requires_both_flow_and_resolved_project(self, client):
        from gcloud.iam_auth.view_interceptors.apigw.create_periodic_task import CreatePeriodicTaskInterceptor

        flow = self.common()
        request = RequestFactory().post("/", {"template_source": "common"}, content_type="application/json")
        request.user = SimpleNamespace(username="bob", tenant_id="default")
        request.project = self.project
        request.is_trust = False
        client.return_value.list_authorized_resources.return_value = []
        action = "common_flow_create_periodic_task"
        project_action = "project_common_create_periodic"
        interceptor = CreatePeriodicTaskInterceptor()
        for flow_allowed, project_allowed in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(flow=flow_allowed, project=project_allowed):
                grants = {
                    ("default", action, "common_flow", str(flow.id)): flow_allowed,
                    ("default", project_action, "project", str(self.project.id)): project_allowed,
                }
                client.return_value.direct_auth.side_effect = lambda tenant, subject, name, resource: grants[
                    tenant, name, resource.type, resource.id
                ]
                client.return_value.direct_auth_by_resources.return_value = {str(flow.id): flow_allowed}
                client.return_value.direct_auth_by_actions.return_value = {
                    project_action: project_allowed,
                    "project_view": True,
                }
                rows = get_common_flow_allowed_actions_for_user_and_project(
                    "bob", [action], [flow.id], self.project.id, "default"
                )
                self.assertEqual(rows[str(flow.id)][action], flow_allowed and project_allowed)
                if flow_allowed and project_allowed:
                    interceptor.process(request, template_id=flow.id, project_id="999")
                else:
                    with self.assertRaises(IAMPermissionDenied):
                        interceptor.process(request, template_id=flow.id, project_id="999")

    def test_function_view_and_apply(self):
        with self.assertRaises(IAMPermissionDenied):
            ScopeResolver().require_global_function_view("alice", "default")
        self.assertEqual(self.policy.call_args.args[1]["action"]["id"], "function_view")
        with patch.object(Client, "get_apply_url", return_value=(True, "", "https://iam.test")) as apply:
            ApplyService().generate_url("default", [PermissionCheck("function_task_view")])
            self.assertEqual(apply.call_args.args[2]["actions"][0]["id"], "function_view")

    @override_settings(IAM_VERSION="v4")
    def test_v4_outage_never_calls_v3(self):
        client = Mock()
        client.direct_auth.side_effect = IAMV4Unavailable()
        with self.assertRaises(IAMV4Unavailable):
            PermissionService(client).is_allowed("bob", "default", self.check)
        self.policy.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    @patch("iam.api.client.http_post", autospec=True)
    def test_v3_tenant_follows_each_policy_grant_and_application_request(self, post):
        from gcloud.iam_auth.v3 import _batch_decisions

        self.query.stop()
        post.return_value = (True, "", {"code": 0, "data": []})
        clients = [client_for("default"), client_for("other")]
        _batch_decisions("alice", "default", ["task_view"], [self.task_resource])
        post.return_value = (True, "", {"code": 0, "data": {"url": "https://example.test/apply"}})
        clients[0].get_apply_url({"system_id": "bk_sops"}, bk_username="alice")
        register_grant_resource_creator_task("alice", "other")
        clients[1].get_apply_url({"system_id": "bk_sops"}, bk_username="alice")
        tenants = [call.kwargs["headers"]["X-Bk-Tenant-Id"] for call in post.call_args_list]
        self.assertEqual(tenants, ["default", "default", "other", "other", "other"])
        self.assertTrue(all(c.args[0].startswith(settings.IAM_V3_GATEWAY + "/") for c in post.call_args_list))
        for invalid in ("", None, " ", "a\nb"):
            with self.assertRaises(IAMV4ProtocolError):
                client_for(invalid)

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    def test_same_user_v3_v4_v3_keeps_tenant_boundary(self):
        task = TaskFlowInstance.objects.create(
            project=self.other,
            pipeline_instance=PipelineInstance.objects.create(instance_id="tenant-switch", creator="alice"),
        )
        resource = res_factory.resources_for_task(task.id, "other")[0]
        check = PermissionCheck("task_view", resource)
        self.policy.return_value = (True, "", eq("task.iam_resource_owner", "alice"))
        for version in ("v3", "v4", "v3"):
            with self.subTest(version=version), override_settings(IAM_VERSION=version):
                service = PermissionService()
                self.assertTrue(service.is_allowed("alice", "other", check))
                with self.assertRaises(IAMResourceNotFound):
                    service.is_allowed("alice", "default", check)
                if version == "v3":
                    scope = ScopeResolver().authorized_scope("alice", "other", "task_view")
                    self.assertEqual(scope.ids("task"), {str(task.id)})

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    @patch("iam.api.client.http_get", autospec=True)
    def test_v3_callback_auth_and_path_are_scoped_to_header(self, get):
        other_task = TaskFlowInstance.objects.create(
            project=self.other,
            pipeline_instance=PipelineInstance.objects.create(instance_id="tenant-test", creator="alice"),
        )
        request = RequestFactory().post(
            "/",
            {
                "type": "task",
                "method": "list_instance",
                "filter": {"resource_type_chain": [{"type": "project"}]},
                "page": {"limit": 20, "offset": 0},
            },
            content_type="application/json",
            HTTP_AUTHORIZATION="Basic " + base64.b64encode(b"bk_iam:test-only").decode(),
        )
        self.assertEqual(json.loads(resource_callback(request).content)["code"], 400)
        get.assert_not_called()
        request.META["HTTP_X_BK_TENANT_ID"] = "other"
        get.return_value = (True, "", {"code": 0, "data": {"token": "test-only"}})
        data = json.loads(resource_callback(request).content)
        self.assertEqual(get.call_args.kwargs["headers"]["X-Bk-Tenant-Id"], "other")
        self.assertEqual(data["code"], 0, data)
        rows = data["data"]["results"]
        self.assertEqual([r["id"] for r in rows], [str(other_task.pk)])
        self.assertEqual(rows[0]["path"][0][0]["id"], str(self.other.pk))
        request.META["HTTP_X_BK_TENANT_ID"] = "default"
        get.return_value = (True, "", {"code": 0, "data": {"token": "different"}})
        self.assertEqual(json.loads(resource_callback(request).content)["code"], 401)

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    @patch("iam.api.client.http_post", autospec=True)
    def test_v3_bulk_grants_split_tenants_and_retry_only_failed_tenant(self, post):
        from gcloud.iam_auth.resource_creator_action.utils import grant_templates_on_commit
        from gcloud.iam_auth.tasks import retry_creator_grant
        from gcloud.tasktmpl3.models import TaskTemplate

        first = TaskTemplate.objects.create(project=self.project, pipeline_template=self._template("first"))
        second = TaskTemplate.objects.create(project=self.other, pipeline_template=self._template("second"))
        success = (True, "", {"code": 0, "data": {}})
        post.side_effect = [success, (False, "failed", None), success]
        with patch.object(retry_creator_grant, "apply_async") as retry:
            with self.captureOnCommitCallbacks(execute=True):
                grant_templates_on_commit([first, second], "flow")
            retry.assert_called_once()
            retry_creator_grant.apply(args=json.loads(json.dumps(retry.call_args.kwargs["args"])), throw=True)
        self.assertEqual(
            [
                (c.kwargs["headers"]["X-Bk-Tenant-Id"], [o["id"] for o in c.args[1]["instances"]])
                for c in post.call_args_list
            ],
            [("default", [first.pk]), ("other", [second.pk]), ("other", [second.pk])],
        )

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    @patch("iam.api.client.http_post", autospec=True, return_value=(True, "", {"code": 0, "data": {}}))
    def test_v3_global_template_grant_only_uses_system_tenant(self, post):
        from gcloud.iam_auth.resource_creator_action.utils import grant_templates_on_commit
        from gcloud.iam_auth.tasks import retry_creator_grant

        shared = CommonTemplate.objects.create(
            pipeline_template=self._template("shared"), tenant_mode="global", tenant_id=""
        )
        with self.captureOnCommitCallbacks(execute=True):
            grant_templates_on_commit([shared], "common_flow")
        retry_creator_grant("common_flow", [(shared.pk, None)], shared.creator, True, "other")
        post.assert_called_once()
        self.assertEqual(post.call_args.kwargs["headers"]["X-Bk-Tenant-Id"], "system")

    @override_settings(BK_IAM_SKIP=False)
    @patch("gcloud.iam_auth.management.commands.ensure_iam_v4_model.ensure_switch_model")
    def test_upgrade_preserves_v3_model_without_global_skip(self, ensure):
        call_command("ensure_iam_v4_model")
        ensure.assert_not_called()
        with override_settings(IAM_VERSION="v4", IAM_V4_MODEL_REGISTRATION_TENANT_ID="system"):
            call_command("ensure_iam_v4_model")
            ensure.assert_called_once_with("system")

    def test_configuration_and_migrations(self):
        validate_settings()
        with override_settings(IAM_VERSION="unknown"), self.assertRaises(ImproperlyConfigured):
            validate_settings()
        with override_settings(ENABLE_MULTI_TENANT_MODE=True):
            validate_settings()
        with override_settings(ENABLE_MULTI_TENANT_MODE=True, IAM_V3_GATEWAY=""), self.assertRaises(
            ImproperlyConfigured
        ):
            validate_settings()
        with self.assertRaises(CommandError):
            call_command("register_iam_v4_model", tenant_id="system")

    @override_settings(IAM_VERSION="v4", BK_IAM_SKIP=False, BK_API_URL_TMPL="https://{api_name}.example.test")
    @patch("gcloud.iam_auth.model_registration._api_request")
    def test_v4_preserves_imported_model_and_handles_missing_system(self, api):
        model, roles = load_models()
        imported = dict(model["system"], managers=["old_manager"], clients=[*model["system"]["clients"], "other"])
        api.side_effect = [imported] + [
            {"count": len(items), "results": items} for items in (model["resource_types"], model["actions"], roles)
        ]
        call_command("ensure_iam_v4_model")
        self.assertEqual([c.args[0].method for c in api.call_args_list], ["GET"] * 4)
        api.side_effect = [{"id": settings.BK_IAM_SYSTEM_ID}]
        with self.assertRaises(IAMV4ProtocolError):
            ensure_switch_model("system")

    @override_settings(
        IAM_VERSION="v4",
        BK_IAM_SKIP=False,
        BK_API_URL_TMPL="https://{api_name}.example.test",
        IAM_V4_SYSTEM_MANAGERS=("manager",),
    )
    @patch("gcloud.iam_auth.model_registration._api_request")
    def test_v4_resume_model_initialization_only_creates_missing_objects(self, api):
        model, roles = load_models()
        empty = {"count": 0, "results": []}
        api.side_effect = [None, model["system"], IAMV4Unavailable("interrupted")]
        with self.assertRaises(CommandError):
            call_command("ensure_iam_v4_model")
        self.assertEqual([c.args[0].method for c in api.call_args_list], ["GET", "POST", "GET"])

        # Simulate partial registration at each level, with unrelated custom metadata and an extra role.
        api.reset_mock()
        system = dict(model["system"], managers=["remote"])
        groups = {"resource_types": model["resource_types"], "actions": model["actions"], "roles": roles}
        existing = [
            dict(count=len(items) - 1, results=[dict(row, name="remote name") for row in items[:-1]])
            for items in groups.values()
        ]
        existing[-1]["results"].append({"id": "custom"})
        existing[-1]["count"] += 1
        api.side_effect = [system, *existing] + [[items[-1]["id"]] for items in groups.values()]
        call_command("ensure_iam_v4_model")
        self.assertEqual([c.args[0].method for c in api.call_args_list], ["GET"] * 4 + ["POST"] * 3)
        for call, (key, items) in zip(api.call_args_list[4:], groups.items()):
            self.assertEqual(call.args[1][key], items[-1:])

        # A later conflict blocks earlier missing objects as well.
        api.reset_mock()
        conflict = dict(roles[0], actions=[])
        api.side_effect = [system, empty, empty, {"count": 1, "results": [conflict]}]
        with self.assertRaises(CommandError):
            call_command("ensure_iam_v4_model")
        self.assertEqual([c.args[0].method for c in api.call_args_list], ["GET"] * 4)

    @override_settings(IAM_VERSION="v4", BK_IAM_SKIP=False, BK_API_URL_TMPL="https://{api_name}.example.test")
    @patch("gcloud.iam_auth.model_registration._api_request")
    def test_v4_switch_checks_later_pages_before_creating_missing_objects(self, api):
        model, roles = load_models()
        first = [{"id": f"custom_{n}"} for n in range(100)]
        total = len(first) + len(roles)
        resources = model["resource_types"]
        actions = model["actions"]
        pages = [
            model["system"],
            {"count": len(resources) - 1, "results": resources[:-1]},
            {"count": len(actions), "results": actions},
            {"count": total, "results": first},
        ]
        for last in (
            {"count": total, "results": [dict(roles[0], actions=[]), *roles[1:]]},
            {"count": total, "results": [first[0], *roles[1:]]},
            {"count": total, "results": []},
            {"count": total + 1, "results": roles},
        ):
            api.reset_mock()
            api.side_effect = [*pages, last]
            with self.assertRaises(CommandError):
                call_command("ensure_iam_v4_model")
            self.assertEqual([c.args[0].method for c in api.call_args_list], ["GET"] * 5)

        api.reset_mock()
        api.side_effect = [*pages, {"count": total, "results": roles}, [resources[-1]["id"]]]
        call_command("ensure_iam_v4_model")
        calls = api.call_args_list
        self.assertEqual([c.args[0].method for c in calls], ["GET"] * 5 + ["POST"])
        self.assertEqual(calls[4].args[1], dict(calls[3].args[1], page=2))
        self.assertEqual(calls[-1].args[1]["resource_types"], resources[-1:])

    @patch.object(Client, "grant_resource_creator_action_attributes", return_value=(True, ""))
    def test_72_queued_grant_without_tenant(self, grant):
        key = "iam:v3:creator:default:alice"
        cache.delete(key)
        self.addCleanup(cache.delete, key)
        with override_settings(IAM_VERSION="v4"):
            register_grant_resource_creator_task.apply(kwargs={"username": "alice"}, throw=True)
            grant.assert_not_called()
            self.assertFalse(cache.get(key))
        register_grant_resource_creator_task.apply(kwargs={"username": "alice"}, throw=True)
        self.assertEqual([c.args[2]["type"] for c in grant.call_args_list], ["task", "clocked_task"])
        self.assertTrue(cache.get(key))

    @patch.object(Client, "grant_resource_creator_action_attributes", return_value=(True, ""))
    def test_queued_v3_grant_ignored_in_v4(self, grant):
        self.addCleanup(cache.delete, "iam:v3:creator:default:alice")
        with override_settings(IAM_VERSION="v4"):
            register_grant_resource_creator_task("alice", "default")
            grant.assert_not_called()
        register_grant_resource_creator_task("alice", "default")
        self.assertEqual([c.args[2]["type"] for c in grant.call_args_list], ["task", "clocked_task"])

    @patch.object(Client, "get_apply_url", return_value=(True, "", "https://iam.example.test/apply"))
    def test_v3_external_apply_preserves_native_resources(self, apply):
        for system, action in (("bk_cmdb", "find_business"), ("bk_job", "access_business")):
            related = {"type": "biz", "system_id": "bk_cmdb", "instances": [[{"type": "biz", "id": "2"}]]}
            payload = {
                "system_id": system,
                "actions": [{"id": action, "related_resource_types": [related]}],
                "environment": {"source_system_id": "bk_sops"},
            }
            request = RequestFactory().post("/", dict(payload, bk_username="other"), content_type="application/json")
            request.user = SimpleNamespace(username="alice", tenant_id="default")
            self.assertTrue(json.loads(apply_perms_url(request).content)["result"])
            self.assertEqual(apply.call_args.args, (None, "alice", payload))
            self.assertTrue(get_iam_client("default").get_apply_url(payload)[0])
            self.assertEqual(apply.call_args.args, (None, settings.SYSTEM_USE_API_ACCOUNT, payload))
        apply.reset_mock()
        for invalid in ({"system_id": "", "actions": [{"id": "a"}]}, {"system_id": "bk_cmdb", "actions": [{}]}):
            with self.assertRaises(IAMV4ProtocolError):
                ApplyService().generate_external_url("default", invalid, "alice")
        with override_settings(IAM_VERSION="v4"), self.assertRaises(IAMV4ProtocolError):
            ApplyService().generate_external_url(
                "default", {"system_id": "bk_cmdb", "actions": [{"id": "find_business"}]}
            )
        apply.assert_not_called()

    @patch("iam.api.http.session.post")
    def test_v3_apply_rejection_preserves_message(self, post):
        post.return_value = Mock(status_code=200, headers={}, content=b"", request=None)
        post.return_value.json.return_value = {"code": 400, "message": "invalid application"}
        for system, action in ((settings.BK_IAM_SYSTEM_ID, "project_view"), ("bk_cmdb", "find_business")):
            payload = {"system_id": system, "actions": [{"id": action}]}
            request = RequestFactory().post("/", payload, content_type="application/json")
            request.user = SimpleNamespace(username="alice", tenant_id="default")
            response = apply_perms_url(request)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                json.loads(response.content),
                {"result": False, "message": "invalid application", "data": {"url": ""}, "code": 0},
            )
            sent = json.loads(json.dumps(post.call_args.kwargs["json"]))
            self.assertEqual(sent["actions"][0]["id"], action)
            self.assertEqual(get_iam_client("default").get_apply_url(payload), (False, "invalid application", ""))

    @patch("iam.api.http.session.post")
    def test_v3_apply_transport_errors_do_not_expose_request(self, post):
        payload = {"system_id": "bk_cmdb", "actions": [{"id": "find_business"}]}
        request = RequestFactory().post("/", payload, content_type="application/json")
        request.user = SimpleNamespace(username="alice", tenant_id="default")
        post.side_effect = [Timeout("sensitive"), Mock(status_code=502, headers={}, content=b"sensitive", request=None)]
        for _ in range(2):
            with self.assertRaises(IAMV4Unavailable) as error:
                apply_perms_url(request)
            response = IAMPermissionDeniedMiddleware(lambda request: None).process_exception(request, error.exception)
            self.assertEqual(response.status_code, 503)
            self.assertNotIn(b"sensitive", response.content)

    def _callback(self, kind, method, language="zh-cn", **filters):
        request = RequestFactory().post(
            "/",
            {"type": kind, "method": method, "page": {"limit": 20, "offset": 0}, "filter": filters},
            content_type="application/json",
            HTTP_AUTHORIZATION="Basic " + base64.b64encode(b"bk_iam:test-only").decode(),
            HTTP_BLUEKING_LANGUAGE=language,
        )
        return json.loads(resource_callback(request).content)

    @patch.object(Client, "get_token", return_value=(True, "", "test-only"))
    def test_v3_common_flow_search_returns_root_path_only_when_requested(self, token):
        flow = self.common()
        row = {"id": str(flow.pk), "display_name": flow.name}
        plain = self._callback("common_flow", "list_instance")
        self.assertEqual(plain["data"]["results"], [row])
        result = self._callback(
            "common_flow",
            "list_instance",
            search={"common_flow": [flow.name]},
            resource_type_chain=[{"type": "common_flow"}],
        )
        self.assertEqual(result["data"], {"count": 1, "results": [dict(row, path=[[]])]})

    @patch.object(Client, "get_token", return_value=(True, "", "test-only"))
    def test_v3_callback_parent_id_with_or_without_type(self, token):
        other = Project.objects.create(name="other project", creator="alice")
        TaskFlowInstance.objects.create(
            project=other, pipeline_instance=PipelineInstance.objects.create(instance_id="same-name", creator="alice")
        )
        for method in ("list_instance", "search_instance"):
            for parent in ({"id": str(self.project.pk)}, {"type": "project", "id": str(self.project.pk)}):
                rows = self._callback("task", method, parent=parent, keyword=self.task.name)
                self.assertEqual([obj["id"] for obj in rows["data"]["results"]], [str(self.task.pk)])
            for parent in ({"id": self.other.pk}, {"type": "task", "id": self.project.pk}):
                self.assertEqual(self._callback("task", method, parent=parent, keyword="switch")["code"], 400)

    @patch.object(Client, "get_token", return_value=(True, "", "test-only"))
    def test_v3_callback_language(self, token):
        for lang, labels, values, owner in (
            ("zh-cn", ["任务类型", "资源创建者"], ["普通任务", "职能化任务"], "资源创建者"),
            ("en", ["Task type", "Resource owner"], ["Normal task", "Functional task"], "Resource Owner"),
        ):
            attrs = self._callback("task", "list_attr", lang)["data"]
            self.assertEqual([a["display_name"] for a in attrs], labels)
            rows = self._callback("task", "list_attr_value", lang, attr="type")["data"]["results"]
            self.assertEqual([a["display_name"] for a in rows], values)
            self.assertEqual(self._callback("clocked_task", "list_attr", lang)["data"][0]["display_name"], owner)

    @patch.object(Client, "grant_resource_creator_actions", side_effect=[(False, "failure"), (True, "")])
    def test_v3_failed_creator_grant_retries_once_without_edit_grants(self, grant):
        from gcloud.iam_auth.resource_creator_action import flow  # noqa
        from gcloud.iam_auth.tasks import retry_creator_grant
        from gcloud.tasktmpl3.models import TaskTemplate

        with patch.object(retry_creator_grant, "apply_async") as schedule:
            with self.captureOnCommitCallbacks(execute=True):
                obj = TaskTemplate.objects.create(project=self.project, pipeline_template=self._template("retry"))
                schedule.assert_not_called()
            schedule.assert_called_once()
            args = json.loads(json.dumps(schedule.call_args.kwargs["args"]))
            self.assertEqual(args, ["flow", [[obj.id, self.project.id]], "alice", False, "default"])
            with override_settings(IAM_VERSION="v4"):
                retry_creator_grant.apply(args=args, throw=True)
            grant.assert_called_once()
            retry_creator_grant.apply(args=args, throw=True)
            with self.captureOnCommitCallbacks(execute=True):
                obj.save()
            self.assertEqual(grant.call_count, 2)
            self.assertEqual(grant.call_args_list[0], grant.call_args_list[1])
            schedule.assert_called_once()

    @patch.object(Client, "grant_batch_resource_creator_actions", side_effect=[TimeoutError(), (True, ""), (False, "")])
    def test_v3_retry_only_failed_unchanged_templates(self, grant):
        from gcloud.iam_auth.resource_creator_action.utils import grant_templates_on_commit
        from gcloud.iam_auth.tasks import retry_creator_grant
        from gcloud.tasktmpl3.models import TaskTemplate

        objs = [
            TaskTemplate.objects.create(project=self.project, pipeline_template=self._template("retry" + str(i)))
            for i in range(4)
        ]
        common = self.common()
        with patch.object(retry_creator_grant, "apply_async") as schedule:
            with self.captureOnCommitCallbacks(execute=True):
                grant_templates_on_commit(objs, "flow")
                grant_templates_on_commit([common], "common_flow")
            schedule.assert_called_once()
            args = json.loads(json.dumps(schedule.call_args.kwargs["args"]))
            TaskTemplate.objects.filter(pk=objs[0].pk).update(is_deleted=True)
            TaskTemplate.objects.filter(pk=objs[1].pk).update(project=self.other)
            PipelineTemplate.objects.filter(template_id=objs[2].pipeline_template_id).update(creator="bob")
            retry_creator_grant.apply(args=args, throw=True)
            self.assertEqual(grant.call_count, 3)
            self.assertEqual([row["id"] for row in grant.call_args.args[2]["instances"]], [objs[3].pk])
            schedule.assert_called_once()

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

    @patch.object(Client, "get_token", return_value=(True, "", "test-only"))
    def test_v3_callback_72_page_limits(self, token):
        def call(kind, method, limit, **filters):
            request = RequestFactory().post(
                "/",
                {"type": kind, "method": method, "page": {"limit": limit, "offset": 0}, "filter": filters},
                content_type="application/json",
                HTTP_AUTHORIZATION="Basic " + base64.b64encode(b"bk_iam:test-only").decode(),
            )
            return json.loads(resource_callback(request).content)

        other = Project.objects.create(name="switch2", creator="alice")
        ids = {str(self.project.id), str(other.id)}
        expression = {"op": "any", "field": "", "value": ""}
        for limit in (0, 1001):
            for kind in ("project", "flow", "common_flow", "mini_app", "periodic_task", "clocked_task"):
                self.assertEqual(call(kind, "list_instance", limit)["code"], 0, kind)
                self.assertEqual(call(kind, "list_instance_by_policy", limit, expression=expression)["code"], 0, kind)
                self.assertEqual(call(kind, "search_instance", limit, keyword="switch")["code"], 422, kind)
            for method in ("list_instance", "search_instance", "list_instance_by_policy"):
                self.assertEqual(call("task", method, limit, keyword="switch", expression=expression)["code"], 422)
        rows = call("project", "list_instance", 0)["data"]["results"]
        self.assertEqual({row["id"] for row in rows}, ids)
        self.assertEqual(len(call("project", "list_instance", 1)["data"]["results"]), 1)
        self.assertEqual(call("project", "search_instance", 1, keyword="switch")["data"]["count"], 1)
        rows = call("project", "list_instance_by_policy", 1, expression=expression)["data"]
        self.assertEqual({row["id"] for row in rows}, ids)

    def request_with_only(self, action):
        # A 7.2 user with a single grant. The IAM SDK evaluates the returned policy.
        def policy(system, payload):
            if payload["action"]["id"] != action:
                return True, "", None
            resources = payload["resources"]
            if not resources:
                return True, "", {"op": "any", "field": "", "value": ""}
            resource = resources[0]
            return True, "", eq(resource["type"] + ".id", resource["id"])

        self.policy.side_effect = policy
        return SimpleNamespace(
            user=SimpleNamespace(username="alice", tenant_id="default"),
            query_params={"project_id": self.project.id, "instance_id": self.task.id},
            data={},
        )

    def test_72_project_detail_needs_project_view_even_on_reexecution(self):
        from gcloud.core.apis.drf.viewsets.project import ProjectPermission

        for action in ("retrieve", "detail"):
            request = self.request_with_only("task_view")
            request.query_params["reexecute_task_id"] = self.task.id
            with self.assertRaises(IAMPermissionDenied):
                ProjectPermission().has_object_permission(request, SimpleNamespace(action=action), self.project)
            self.assertTrue(
                ProjectPermission().has_object_permission(
                    self.request_with_only("project_view"), SimpleNamespace(action=action), self.project
                )
            )

    def test_72_operation_records_use_project_permission(self):
        from gcloud.contrib.operate_record.apis.drf.viewsets.operate_record import (
            TaskOperateRecordSetPermission,
            TemplateOperateRecordSetPermission,
        )

        view = SimpleNamespace(action="list")
        for permission, action in (
            (TaskOperateRecordSetPermission(), "task_view"),
            (TemplateOperateRecordSetPermission(), "flow_view"),
        ):
            with self.assertRaises(IAMPermissionDenied):
                permission.has_permission(self.request_with_only(action), view)
            self.assertTrue(permission.has_permission(self.request_with_only("project_view"), view))
            self.assertEqual(self.policy.call_args.args[1]["resources"][0]["type"], "project")
        with override_settings(IAM_VERSION="v4"):
            self.assertEqual(TaskOperateRecordSetPermission().actions["list"].iam_action, "task_view")
            self.assertEqual(TemplateOperateRecordSetPermission().actions["list"].iam_action, "flow_view")

    @patch("gcloud.contrib.function.api.bk_audit_add_event_on_commit")
    def test_72_transfer_requires_function_view_and_current_claimant(self, audit):
        from rest_framework.exceptions import ValidationError

        from gcloud.contrib.function.api import FunctionTaskClaimantTransferView
        from gcloud.contrib.function.models import FunctionTask

        get_user_model().objects.create(username="bob", tenant_id="default")
        record = FunctionTask.objects.create(task=self.task, creator="other", claimant="alice", status="claimed")
        view = FunctionTaskClaimantTransferView()
        request = self.request_with_only("task_claim")
        request.data = {"id": record.pk, "claimant": "bob"}
        with self.assertRaises(IAMPermissionDenied):
            view.post(request)
        self.request_with_only("function_view")
        self.assertTrue(view.post(request).data["result"])
        record.refresh_from_db()
        self.assertEqual(record.claimant, "bob")
        with self.assertRaises(ValidationError):
            view.post(request)
        audit.assert_called_once()

    def test_72_batch_status_uses_existing_project_gate_only(self):
        from gcloud.iam_auth.view_interceptors.apigw.project_view import ProjectViewInterceptor

        request = self.request_with_only("task_view")
        request.is_trust = False
        request.project = self.project
        with self.assertRaises(IAMPermissionDenied):
            ProjectViewInterceptor().process(request)
        self.request_with_only("project_view")
        ProjectViewInterceptor().process(request)
        self.policy.reset_mock()
        require_task_status("alice", "default", [self.task])
        self.policy.assert_not_called()
        with override_settings(IAM_VERSION="v4"), patch("gcloud.iam_auth.v4.IAMV4Client") as iam:
            iam.return_value.direct_auth_by_resources.return_value = {str(self.task.id): False}
            with self.assertRaises(IAMPermissionDenied):
                require_task_status("bob", "default", [self.task])

    @patch.object(Client, "policy_query_by_actions")
    def test_72_common_management_requires_create_or_an_edit_or_delete_policy(self, policies):
        self.assertFalse(CommonTemplate.objects.filter(pk=999).exists())
        policies.return_value = (True, "", [{"condition": {}}, {"condition": None}])
        self.assertFalse(_has_common_flow_management_permission("alice", "default"))
        self.assertEqual(
            policies.call_args.args[0]["actions"], [{"id": "common_flow_edit"}, {"id": "common_flow_delete"}]
        )
        policies.return_value = (True, "", [{"condition": eq("common_flow.id", "999")}])
        self.assertTrue(_has_common_flow_management_permission("alice", "default"))
        policies.return_value = (False, "unavailable", None)
        with self.assertRaises(IAMV4Unavailable):
            _has_common_flow_management_permission("alice", "default")
        policies.reset_mock()
        self.policy.return_value = (True, "", {"op": "any", "field": "", "value": ""})
        self.assertTrue(_has_common_flow_management_permission("alice", "default"))
        policies.assert_not_called()

    @patch.object(Client, "get_apply_url", return_value=(True, "", "https://iam.example.test/apply"))
    def test_72_common_application_preserves_both_resources_and_username(self, apply):
        flow = self.common()
        for action in ("common_flow_create_task", "common_flow_create_periodic_task"):
            related = [
                {"type": kind, "instances": [[{"type": kind, "id": pk}]]}
                for kind, pk in (("common_flow", flow.id), ("project", self.project.id))
            ]
            payload = {
                "system_id": settings.BK_IAM_SYSTEM_ID,
                "actions": [{"id": action, "related_resource_types": related}],
            }
            request = RequestFactory().post("/", payload, content_type="application/json")
            request.user = SimpleNamespace(username="alice", tenant_id="default")
            self.assertTrue(json.loads(apply_perms_url(request).content)["result"])
            _, user, data = apply.call_args.args
            self.assertEqual(user, "alice")
            self.assertEqual([a["id"] for a in data["actions"]], [action])
            self.assertEqual(
                {r["type"] for r in data["actions"][0]["related_resource_types"]}, {"common_flow", "project"}
            )

    @override_settings(
        IAM_V3_GATEWAY="", IAM_V3_INNER_HOST="https://iam.example.test", BK_PAAS_ESB_HOST="https://esb.example.test"
    )
    def test_72_direct_connection_and_single_tenant_boundary(self):
        validate_settings()
        with patch("gcloud.iam_auth.v3.IAM") as sdk:
            client_for("default")
            self.assertEqual(sdk.call_args.args, (settings.IAM_V3_APP_CODE, settings.IAM_V3_APP_SECRET))
            self.assertEqual(sdk.call_args.kwargs["bk_iam_host"], settings.IAM_V3_INNER_HOST)
            self.assertEqual(sdk.call_args.kwargs["bk_paas_host"], settings.BK_PAAS_ESB_HOST)
            with self.assertRaises(IAMV4ProtocolError):
                client_for("other")
            sdk.assert_called_once()

    @patch.object(Client, "grant_resource_creator_actions", return_value=(True, ""))
    def test_import_uses_final_creator_once_and_v4_has_no_grants(self, grant):
        from gcloud.iam_auth.resource_creator_action import flow  # noqa
        from gcloud.tasktmpl3.models import TaskTemplate
        from pipeline_web.wrapper import PipelineTemplateWebWrapper as Wrapper

        PipelineTemplate.objects.create(
            template_id="new",
            name="import",
            snapshot=Snapshot.objects.create(
                md5sum="new", data={"activities": {}, "gateways": {}, "flows": {}, "events": {}, "constants": {}}
            ),
        )
        data = {
            "template": {"31": {"id": 31, "pipeline_template_str_id": "old"}},
            "pipeline_template_data": {"template": {}},
        }
        info = {"override_template": [], "new_template": [{"id": 31, "name": "import"}]}
        with self.captureOnCommitCallbacks(execute=True), patch.object(
            Wrapper, "import_templates", return_value={Wrapper.ID_MAP_KEY: {"old": "new"}}
        ):
            TaskTemplate.objects._perform_import(
                data,
                info,
                True,
                lambda row: {"project": self.project, "pipeline_template_id": row["pipeline_template_id"]},
                "alice",
            )
            grant.assert_not_called()
        grant.assert_called_once()
        self.assertEqual(grant.call_args.args[1], "alice")
        self.assertEqual(grant.call_args.args[2]["creator"], "alice")
        with override_settings(IAM_VERSION="v4"), self.captureOnCommitCallbacks(execute=True):
            self.common()
        call_command("ensure_iam_v4_model")
        grant.assert_called_once()

    def _template(self, tid, creator="alice"):
        return PipelineTemplate.objects.create(
            template_id=tid,
            name=tid,
            creator=creator,
            snapshot=Snapshot.objects.create(
                md5sum=tid, data={"activities": {}, "gateways": {}, "flows": {}, "events": {}, "constants": {}}
            ),
        )

    @patch.object(Client, "grant_batch_resource_creator_actions", return_value=(True, ""))
    def test_restored_flow_uses_final_creator_but_active_override_does_not_regrant(self, grant):
        from gcloud.iam_auth.resource_creator_action import common_flow, flow  # noqa
        from gcloud.tasktmpl3.models import TaskTemplate
        from pipeline_web.wrapper import PipelineTemplateWebWrapper as Wrapper

        for kind, model, defaults in (
            ("flow", TaskTemplate, {"project": self.project}),
            ("common_flow", CommonTemplate, {}),
        ):
            obj = model.objects.create(
                pipeline_template=self._template(kind + "old", "bob"), is_deleted=True, **defaults
            )
            new = self._template(kind + "new", "bob")
            data = {
                "template": {str(obj.id): {"id": obj.id, "pipeline_template_str_id": "old"}},
                "pipeline_template_data": {"template": {}},
            }
            info = {"override_template": [], "new_template": [{"id": obj.id, "name": "import"}]}
            grant.reset_mock()
            with patch.object(Wrapper, "import_templates", return_value={Wrapper.ID_MAP_KEY: {"old": new.template_id}}):
                for user in ["alice", "editor"]:
                    with self.captureOnCommitCallbacks(execute=True):
                        model.objects._perform_import(
                            data,
                            info,
                            True,
                            lambda row: dict(
                                defaults, pipeline_template_id=row["pipeline_template_id"], is_deleted=False
                            ),
                            user,
                        )
                    obj.refresh_from_db()
                    self.assertEqual(obj.creator, "alice")
                    grant.assert_called_once()
                    self.assertEqual(grant.call_args.args[2]["type"], kind)
                    self.assertEqual(grant.call_args.args[2]["creator"], "alice")

    @override_settings(IAM_VERSION="v4")
    @patch.object(Client, "grant_batch_resource_creator_actions")
    @patch.object(Client, "grant_resource_creator_actions")
    def test_v4_override_preserves_original_creator_rules(self, single, batch):
        from gcloud.tasktmpl3.models import TaskTemplate
        from pipeline_web.wrapper import PipelineTemplateWebWrapper as Wrapper

        for model, defaults in ((TaskTemplate, {"project": self.project}), (CommonTemplate, {})):
            for case in ("active", "restored_same", "restored_changed"):
                key = model.__name__ + case
                original = self._template(key, "bob")
                obj = model.objects.create(pipeline_template=original, is_deleted=case != "active", **defaults)
                target = self._template(key + "new", "bob") if case == "restored_changed" else original
                data = {
                    "template": {str(obj.pk): {"pipeline_template_str_id": "source"}},
                    "pipeline_template_data": {"template": {}},
                }
                info = {"override_template": [], "new_template": [{"id": obj.pk, "name": key}]}
                with self.captureOnCommitCallbacks(execute=True), patch.object(
                    Wrapper, "import_templates", return_value={Wrapper.ID_MAP_KEY: {"source": target.template_id}}
                ):
                    model.objects._perform_import(
                        data,
                        info,
                        True,
                        lambda row: dict(defaults, pipeline_template_id=row["pipeline_template_id"], is_deleted=False),
                        "alice",
                    )
                obj.refresh_from_db()
                self.assertEqual(obj.creator, "bob" if case == "active" else "alice")
                if case == "restored_changed":
                    original.refresh_from_db()
                    self.assertEqual(original.creator, "bob")
        single.assert_not_called()
        batch.assert_not_called()

    @patch.object(Client, "grant_batch_resource_creator_actions", return_value=(True, ""))
    @patch.object(Client, "grant_resource_creator_actions")
    def test_bulk_import_grants_once_after_commit(self, single, batch):
        from gcloud.iam_auth.resource_creator_action import common_flow, flow  # noqa
        from gcloud.tasktmpl3.models import TaskTemplate
        from pipeline_web.wrapper import PipelineTemplateWebWrapper as Wrapper

        for kind, model, defaults in (
            ("flow", TaskTemplate, {"project": self.project}),
            ("common_flow", CommonTemplate, {}),
        ):
            ids = {str(i): self._template(kind + str(i), "bob").template_id for i in range(5)}
            data = {
                "template": {k: {"pipeline_template_str_id": k} for k in ids},
                "pipeline_template_data": {"template": {}},
            }
            info = {"override_template": [], "new_template": [{"id": k, "name": v} for k, v in ids.items()]}
            batch.reset_mock()
            with self.captureOnCommitCallbacks(execute=True), patch.object(
                Wrapper, "import_templates", return_value={Wrapper.ID_MAP_KEY: ids}
            ):
                result = model.objects._perform_import(
                    data,
                    info,
                    False,
                    lambda row: dict(defaults, pipeline_template_id=row["pipeline_template_id"]),
                    "alice",
                )
                batch.assert_not_called()
            batch.assert_called_once()
            payload = batch.call_args.args[2]
            self.assertEqual((payload["type"], payload["creator"], batch.call_args.args[1]), (kind, "alice", "alice"))
            self.assertEqual({item["id"]: item["name"] for item in payload["instances"]}, result["data"]["flows"])
            self.assertEqual(len(payload["instances"]), 5)
            for item in payload["instances"]:
                if kind == "flow":
                    self.assertEqual(
                        item["ancestors"],
                        [{"system": settings.BK_IAM_SYSTEM_ID, "type": "project", "id": self.project.id}],
                    )
                else:
                    self.assertNotIn("ancestors", item)
        single.assert_not_called()

    @patch.object(Client, "grant_batch_resource_creator_actions", return_value=(True, ""))
    def test_bulk_grant_skips_rollback_and_ineligible_templates(self, batch):
        from gcloud.iam_auth.resource_creator_action.utils import grant_templates_on_commit
        from gcloud.tasktmpl3.models import TaskTemplate

        templates = [
            TaskTemplate.objects.create(project=self.project, pipeline_template=self._template("bulk" + str(i)))
            for i in range(4)
        ]
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                grant_templates_on_commit(templates, "flow")
                transaction.set_rollback(True)
            with override_settings(IAM_VERSION="v4"):
                grant_templates_on_commit(templates, "flow")
        batch.assert_not_called()
        with self.captureOnCommitCallbacks(execute=True):
            grant_templates_on_commit(templates, "flow")
            TaskTemplate.objects.filter(pk=templates[0].pk).update(is_deleted=True)
            TaskTemplate.objects.filter(pk=templates[1].pk).update(project=self.other)
            PipelineTemplate.objects.filter(template_id=templates[2].pipeline_template_id).update(creator="bob")
        self.assertEqual(
            {call.args[1]: [obj["id"] for obj in call.args[2]["instances"]] for call in batch.call_args_list},
            {"alice": [templates[3].pk], "bob": [templates[2].pk]},
        )

    @patch.object(Client, "grant_resource_creator_actions", return_value=(True, ""))
    @patch("gcloud.contrib.appmaker.models.create_maker_app")
    def test_mini_app_grants_only_after_successful_activation(self, create, grant):
        from gcloud.contrib.appmaker.models import AppMaker
        from gcloud.iam_auth.resource_creator_action import mini_app  # noqa
        from gcloud.tasktmpl3.models import TaskTemplate

        t = TaskTemplate.objects.create(project=self.project, pipeline_template=self._template("app"))
        params = {
            "id": "0",
            "username": "alice",
            "template_id": t.id,
            "name": "my app",
            "desc": "desc",
            "link_prefix": "https://example.test",
            "logo_content": None,
        }
        self.policy.return_value = (True, "", {"op": "any", "field": "", "value": ""})
        create.return_value = {"result": False, "message": "failed"}
        with self.captureOnCommitCallbacks(execute=True):
            ok, _ = AppMaker.objects.save_app_maker(self.project.id, "default", params)
        self.assertFalse(ok)
        grant.assert_not_called()
        create.return_value = {"result": True, "data": {"bk_light_app_code": "example"}}
        for fake in [False, True]:
            grant.reset_mock()
            with self.captureOnCommitCallbacks(execute=True):
                ok, app = AppMaker.objects.save_app_maker(self.project.id, "default", params, fake=fake)
                grant.assert_not_called()
            self.assertTrue(ok)
            self.assertFalse(app.is_deleted)
            with self.captureOnCommitCallbacks(execute=True):
                app.save()
            grant.assert_called_once()
            self.assertEqual(grant.call_args.args[2]["id"], app.id)
            self.assertEqual(grant.call_args.args[2]["type"], "mini_app")
        with override_settings(IAM_VERSION="v4"), self.captureOnCommitCallbacks(execute=True):
            AppMaker.objects.save_app_maker(self.project.id, "default", params, fake=True)
        grant.assert_called_once()

    def test_72_mini_app_list_needs_project_view_but_detail_needs_mini_app_view(self):
        from gcloud.contrib.appmaker.models import AppMaker
        from gcloud.core.apis.drf.viewsets.appmaker import AppmakerListViewSet, AppmakerPermission
        from gcloud.tasktmpl3.models import TaskTemplate

        t = TaskTemplate.objects.create(project=self.project, pipeline_template=self._template("app-list"))
        app = AppMaker.objects.create(project=self.project, task_template=t, creator="bob", name="visible")
        AppMaker.objects.create(project=self.project, task_template=t, creator="bob", is_deleted=True)
        AppMaker.objects.create(project=self.other, task_template=t, creator="bob")
        view = AppmakerListViewSet()
        view.action = "list"
        request = SimpleNamespace(
            user=SimpleNamespace(username="alice", tenant_id="default"),
            query_params={"project__id": str(self.project.id)},
            data={},
            method="GET",
        )
        view.request = request
        with self.assertRaises(IAMPermissionDenied):
            AppmakerPermission().has_permission(request, view)
        self.policy.side_effect = lambda _, r: (
            True,
            "",
            eq("project.id", str(self.project.id)) if r["action"]["id"] == "project_view" else None,
        )
        self.assertTrue(AppmakerPermission().has_permission(request, view))
        self.assertEqual(list(view.get_queryset()), [app])
        self.assertEqual(view.capabilities(request).data, {"can_view": True, "can_create": False})
        view.action = "retrieve"
        with self.assertRaises(IAMPermissionDenied):
            AppmakerPermission().has_object_permission(request, view, app)

    def test_fast_switch_does_not_cache_skipped_or_failed_grants(self):
        from gcloud.iam_auth.signals.handlers import user_enter_handler

        key = "iam:v3:creator:default:alice"
        pending = key + ":pending"
        cache.delete_many([key, pending])
        self.addCleanup(cache.delete_many, [key, pending])
        with patch.object(register_grant_resource_creator_task, "delay") as queue, patch.object(
            Client, "grant_resource_creator_action_attributes"
        ) as grant:
            user_enter_handler("alice")
            with override_settings(IAM_VERSION="v4"):
                register_grant_resource_creator_task("alice", "default")
                user_enter_handler("alice")
            grant.assert_not_called()
            user_enter_handler("alice")
            self.assertEqual(queue.call_count, 1)
            self.assertTrue(cache.get(pending))
            grant.side_effect = [(True, ""), (False, "failed"), (True, ""), (True, "")]
            with self.assertRaises(RuntimeError):
                register_grant_resource_creator_task("alice", "default")
            self.assertFalse(cache.get(key))
            user_enter_handler("alice")
            self.assertEqual(queue.call_count, 1)
            cache.delete(pending)  # Simulate the short throttle expiring after failure.
            user_enter_handler("alice")
            self.assertEqual(queue.call_count, 2)
            register_grant_resource_creator_task("alice", "default")
            cache.delete(pending)
            self.assertTrue(cache.get(key))
            user_enter_handler("alice")
            self.assertEqual(queue.call_count, 2)

    @override_settings(IAM_VERSION="v4", BK_IAM_SKIP=False, BK_API_URL_TMPL="https://{api_name}.example.test")
    @patch("gcloud.iam_auth.model_registration._api_request")
    def test_switch_refuses_mismatched_model_without_writing(self, api):
        model, roles = load_models()
        for field, bad_value in (
            ("id", "other-system"),
            ("name", ""),
            ("clients", []),
            ("ancestors", ["wrong"]),
            ("resource_type_id", "wrong"),
            ("actions", []),
        ):
            with self.subTest(field=field):
                system, resources, actions, role_list = deepcopy(
                    (model["system"], model["resource_types"], model["actions"], roles)
                )
                obj = {
                    "id": system,
                    "name": system,
                    "clients": system,
                    "ancestors": resources[0],
                    "resource_type_id": actions[0],
                    "actions": role_list[0],
                }[field]
                system["callback_url"] = "https://old.example.test/"
                obj[field] = bad_value
                api.side_effect = [system] + [
                    {"count": len(items), "results": items} for items in (resources, actions, role_list)
                ]
                with self.assertRaises(CommandError):
                    call_command("ensure_iam_v4_model")
                self.assertTrue(all(c.args[0].method == "GET" for c in api.call_args_list))
