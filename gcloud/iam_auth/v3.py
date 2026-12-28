"""IAM V3 adapter for single-tenant and multi-tenant installations."""

import json

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Case, CharField, F, Value, When
from django.db.models.functions import Cast, Concat
from iam import IAM, Action, MultiActionRequest, Request, Resource, Subject
from iam.api.client import Client
from iam.eval.expression import make_expression
from iam.eval.object import ObjectSet

from gcloud.constants import SYSTEM_TENANT_ID, TENANT_MODE_GLOBAL
from gcloud.iam_auth.backends import PermissionBackend
from gcloud.iam_auth.conf import COMMON_FLOW_PROJECT_ACTION_PAIRS, IAMMeta
from gcloud.iam_auth.exceptions import IAMApplyRejected, IAMV4ProtocolError, IAMV4Unavailable
from gcloud.iam_auth.repository import local_resource_queryset
from gcloud.iam_auth.types import AuthorizedScope, PermissionCheck

PROJECT_ACTIONS = {v: k for k, v in COMMON_FLOW_PROJECT_ACTION_PAIRS.items()}
SPECIAL_ACTIONS = PROJECT_ACTIONS.keys() | COMMON_FLOW_PROJECT_ACTION_PAIRS.keys() | {IAMMeta.FUNCTION_TASK_VIEW_ACTION}


class TenantClient(Client):
    """Add the bk-iam 2.x tenant header while retaining 1.3.6 for 7.2 direct connections."""

    def __init__(self, tenant_id):
        super().__init__(
            settings.IAM_V3_APP_CODE, settings.IAM_V3_APP_SECRET, bk_apigateway_url=settings.IAM_V3_GATEWAY
        )
        self.tenant_id = tenant_id

    def _call_api(self, http_func, host, path, data, headers, timeout=None):
        headers = {**headers, "X-Bk-Tenant-Id": self.tenant_id}
        return super()._call_api(http_func, host, path, data, headers, timeout)


def valid_tenant(tenant_id):
    if not settings.ENABLE_MULTI_TENANT_MODE:
        return tenant_id == "default"
    return (
        isinstance(tenant_id, str)
        and tenant_id.isascii()
        and tenant_id.isprintable()
        and bool(tenant_id)
        and " " not in tenant_id
    )


def _make_client(tenant_id, factory):
    if settings.IAM_VERSION != "v3" or not valid_tenant(tenant_id):
        raise IAMV4ProtocolError("invalid IAM V3 tenant")
    if settings.ENABLE_MULTI_TENANT_MODE:
        client = TenantClient(tenant_id)
        if factory is Client:
            return client
        # Only replace the transport on this IAM instance. No shared SDK or thread-local state.
        iam = IAM(settings.IAM_V3_APP_CODE, settings.IAM_V3_APP_SECRET, bk_apigateway_url=settings.IAM_V3_GATEWAY)
        iam._client = client
        return iam
    # BK_IAM_SKIP only controls registration. Never construct DummyIAM.
    return factory(
        settings.IAM_V3_APP_CODE,
        settings.IAM_V3_APP_SECRET,
        bk_apigateway_url=settings.IAM_V3_GATEWAY,
        bk_iam_host=settings.IAM_V3_INNER_HOST,
        bk_paas_host=settings.BK_PAAS_ESB_HOST,
    )


def client_for(tenant_id):
    return _make_client(tenant_id, IAM)


def sdk_resource(resource):
    # The SDK mutates attributes while evaluating id expressions.
    return Resource(settings.BK_IAM_SYSTEM_ID, resource.type, str(resource.id), dict(resource.attribute or {}))


def request_for(username, action_id, resources=()):
    return Request(
        settings.BK_IAM_SYSTEM_ID,
        Subject("user", username),
        Action(action_id),
        [sdk_resource(r) for r in resources],
        {},
    )


def policy_queryset(resource_type, tenant_id):
    """Use the same resource attributes for V3 SQL filters and point checks."""
    from gcloud.iam_auth.resource_api_v4.providers import PROVIDERS

    spec = PROVIDERS[resource_type].spec
    qs = local_resource_queryset(resource_type, tenant_id)
    keys = {"id": "id", "name": spec.name_lookup}
    if spec.approver_lookups and resource_type != "project":
        keys["iam_resource_owner"] = keys["owner"] = spec.approver_lookups[0]
    if resource_type == "common_flow" and tenant_id != SYSTEM_TENANT_ID:
        qs = qs.annotate(
            iam_owner=Case(
                When(tenant_mode=TENANT_MODE_GLOBAL, then=Value("")),
                default=F("pipeline_template__creator"),
                output_field=CharField(),
            )
        )
        keys["iam_resource_owner"] = keys["owner"] = "iam_owner"
    if spec.parent_field:
        qs = qs.annotate(iam_path=Concat(Value("/project,"), Cast("project_id", CharField()), Value("/")))
        keys["_bk_iam_path_"] = "iam_path"
    if resource_type == "task":
        keys["type"] = "flow_type"
    return qs, {f"{resource_type}.{name}": field for name, field in keys.items()}


def _without_project(condition):
    # Without a project, even a negative comparison (project.id != X) cannot establish access.
    # An empty OR is false in the SDK. Keep independent flow-only branches of an OR intact.
    if condition["op"] in ("AND", "OR"):
        return dict(condition, content=[_without_project(child) for child in condition["content"]])
    if condition["op"] != "any" and condition["field"].startswith("project."):
        return {"op": "OR", "content": []}
    return condition


def _batch_decisions(username, tenant_id, actions, resources, project=None):
    """Fetch the 7.2 policy set once. SDK batch_is_allowed cannot evaluate flow/project pairs."""
    result = {str(r.id): dict.fromkeys(actions, False) for r in resources}
    if not actions or not resources:
        return result
    request = MultiActionRequest(
        settings.BK_IAM_SYSTEM_ID, Subject("user", username), [Action(a) for a in actions], [], {}
    )
    request.validate()
    ok, _, policies = _make_client(tenant_id, Client).v2_policy_query_by_actions(request.system, request.to_dict())
    if not ok:
        raise IAMV4Unavailable("IAM V3 batch policy query failed")
    if policies is None:
        return result
    if not isinstance(policies, list):
        raise IAMV4ProtocolError("invalid IAM V3 batch policies")
    expressions = {}
    for row in policies:
        try:
            action = row["action"]["id"]
            condition = row["condition"]
            if action in actions and condition:
                if project is None and action in COMMON_FLOW_PROJECT_ACTION_PAIRS:
                    condition = _without_project(condition)
                expressions[action] = make_expression(condition)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise IAMV4ProtocolError("invalid IAM V3 batch policy") from error

    for resource in resources:
        objects = ObjectSet()
        attrs = dict(resource.attribute or {}, id=str(resource.id))
        objects.add_object(resource.type, attrs)
        if project is not None:
            pair = ObjectSet()
            pair.add_object(resource.type, attrs)
            pair.add_object(project.type, dict(project.attribute or {}, id=str(project.id)))
        for action, expr in expressions.items():
            context = objects
            if project is not None and action in COMMON_FLOW_PROJECT_ACTION_PAIRS:
                context = pair
            elif action == IAMMeta.COMMON_FLOW_CREATE_ACTION:
                context = ObjectSet()
            result[str(resource.id)][action] = bool(expr.eval(context))
    return result


class V3Backend(PermissionBackend):
    local_creator = False
    project_detail_alternatives = False
    project_level_records = True
    task_status_requires_task_view = False
    common_create_requires_project = True
    function_list_action = IAMMeta.FUNCTION_VIEW_ACTION
    project_level_app_list = True

    @staticmethod
    def has_common_flow_management_access(username, tenant_id):
        # 7.2 checks for a policy even if no current flow matches its scope.
        actions = [Action(IAMMeta.COMMON_FLOW_EDIT_ACTION), Action(IAMMeta.COMMON_FLOW_DELETE_ACTION)]
        request = MultiActionRequest(settings.BK_IAM_SYSTEM_ID, Subject("user", username), actions, [], None)
        ok, _, policies = _make_client(tenant_id, Client).policy_query_by_actions(request.to_dict())
        if not ok:
            raise IAMV4Unavailable("IAM V3 common flow policy query failed")
        if not isinstance(policies, list) or not all(isinstance(row, dict) for row in policies):
            raise IAMV4ProtocolError("invalid IAM V3 common flow policies")
        return any(row.get("condition") for row in policies)

    @staticmethod
    def transfer_check(task):
        return PermissionCheck(IAMMeta.FUNCTION_VIEW_ACTION)

    @staticmethod
    def checks_for_payload(checks):
        # Both the 499 response and the apply URL use one V3 action for the flow/project pair.
        for check in checks:
            if check.action_id == IAMMeta.FUNCTION_TASK_VIEW_ACTION:
                yield PermissionCheck(IAMMeta.FUNCTION_VIEW_ACTION)
            else:
                yield PermissionCheck(PROJECT_ACTIONS.get(check.action_id, check.action_id), check.resource)

    @staticmethod
    def apply_url(tenant_id, username, *, checks=None, external=None):
        if external is not None:
            # V3 accepts the issuing system's native application, including cross-system resources.
            system = external.get("system_id") if isinstance(external, dict) else None
            if not isinstance(system, str) or not system.strip() or system == settings.BK_IAM_SYSTEM_ID:
                raise IAMV4ProtocolError("invalid external permission system")
            actions = external.get("actions")
            if not isinstance(actions, list) or not actions:
                raise IAMV4ProtocolError("permission actions are required")
            for action in actions:
                if not isinstance(action, dict) or not isinstance(action.get("id"), str) or not action["id"].strip():
                    raise IAMV4ProtocolError("permission action is invalid")
                if not isinstance(action.get("related_resource_types", []), list):
                    raise IAMV4ProtocolError("related resource types must be a list")
            # Only forward application fields. The ESB SDK adds credentials to this dict in place.
            application = {
                k: external[k] for k in ("system_id", "system_name", "actions", "environment") if k in external
            }
        else:
            application = application_for(checks)
        ok, message, url = client_for(tenant_id).get_apply_url(application, bk_username=username)
        if not ok:
            # bk-iam 1.3.6 also returns HTTP failures as (False, message, "").
            # Its transport diagnostics include the request body and may contain ESB credentials.
            if (
                not isinstance(message, str)
                or not message
                or message.startswith(("http error!", "request:", "request to iam server fail"))
            ):
                raise IAMV4Unavailable("IAM V3 apply URL unavailable")
            raise IAMApplyRejected(message)
        if not isinstance(url, str) or not url:
            raise IAMV4Unavailable("IAM V3 apply URL unavailable")
        return url

    @classmethod
    def common_flow_list_actions(cls, username, tenant_id, actions, resources_list, project_id):
        from gcloud.iam_auth import res_factory

        if len(actions) == 1 and actions[0] == IAMMeta.COMMON_FLOW_VIEW_ACTION:
            return super().common_flow_list_actions(username, tenant_id, actions, resources_list, project_id)

        # A project-free listing is only a 7.2 display hint. Creation always requires the full pair.
        project = None
        if project_id is not None:
            projects = res_factory.resources_for_project(project_id, tenant_id)
            if not projects:
                return {}
            project = projects[0]
        return _batch_decisions(username, tenant_id, actions, [r for r, in resources_list], project)

    @staticmethod
    def common_flow_decisions(username, tenant_id, actions, resources_list, project):
        result = _batch_decisions(username, tenant_id, actions, [r for r, in resources_list], project)
        pairs = [a for a in actions if a in COMMON_FLOW_PROJECT_ACTION_PAIRS]
        for row in result.values():
            # The UI needs both flags, but V3 has just one policy for this pair.
            for action in pairs:
                row[COMMON_FLOW_PROJECT_ACTION_PAIRS[action]] = row[action]
        return result

    def __init__(self, client=None):
        self.client = client or client_for

    def allowed(self, username, tenant_id, check):
        action = check.action_id
        if action in PROJECT_ACTIONS or action in COMMON_FLOW_PROJECT_ACTION_PAIRS:
            # Incomplete pairs must never authorize creation.
            return False
        if action == IAMMeta.FUNCTION_TASK_VIEW_ACTION:
            action = IAMMeta.FUNCTION_VIEW_ACTION
            resources = []
        else:
            resources = [check.resource] if check.resource else []
        return self.client(tenant_id).is_allowed(request_for(username, action, resources))

    def all_allowed(self, username, tenant_id, checks):
        return not self.missing(username, tenant_id, checks)

    def missing(self, username, tenant_id, checks):
        # Both conditions must hold in ONE V3 policy. Never combine independent
        # decisions for (template A, project X) and (template B, project Y).
        missing = []
        pairs = set()
        for action, project_action in COMMON_FLOW_PROJECT_ACTION_PAIRS.items():
            flows = [c for c in checks if c.action_id == action]
            projects = [c for c in checks if c.action_id == project_action]
            if not flows and not projects:
                continue
            if len(flows) != 1 or len(projects) != 1:
                raise IAMV4ProtocolError("common flow creation requires one template and one project")
            pairs.update((action, project_action))
            request = request_for(username, action, [flows[0].resource, projects[0].resource])
            if not self.client(tenant_id).is_allowed(request):
                missing.extend((flows[0], projects[0]))
        return missing + [c for c in checks if c.action_id not in pairs and not self.allowed(username, tenant_id, c)]

    def allowed_actions(self, username, tenant_id, action_ids, resource):
        regular = [a for a in action_ids if a not in SPECIAL_ACTIONS]
        if len(regular) < 2:
            return super().allowed_actions(username, tenant_id, action_ids, resource)
        request = MultiActionRequest(
            settings.BK_IAM_SYSTEM_ID,
            Subject("user", username),
            [Action(a) for a in regular],
            [sdk_resource(resource)] if resource else [],
            {},
        )
        decisions = self.client(tenant_id).resource_multi_actions_allowed(request)
        result = {a: decisions.get(a, False) for a in regular}
        result.update(super().allowed_actions(username, tenant_id, SPECIAL_ACTIONS.intersection(action_ids), resource))
        return result

    def allowed_resource_actions(self, username, tenant_id, action_ids, resources):
        # Keep incomplete pairs denied and map the system-wide function permission separately.
        regular = [a for a in action_ids if a not in SPECIAL_ACTIONS]
        if len(regular) < 2:
            return super().allowed_resource_actions(username, tenant_id, action_ids, resources)
        result = _batch_decisions(username, tenant_id, regular, resources)
        for action in SPECIAL_ACTIONS.intersection(action_ids):
            for rid, allowed in self.allowed_resources(username, tenant_id, action, resources).items():
                result[rid][action] = allowed
        return result

    def allowed_resources(self, username, tenant_id, action, resources):
        if not resources:
            return {}
        ids = [str(r.id) for r in resources]
        if action in PROJECT_ACTIONS or action in COMMON_FLOW_PROJECT_ACTION_PAIRS:
            return dict.fromkeys(ids, False)
        if action == IAMMeta.FUNCTION_TASK_VIEW_ACTION:
            return dict.fromkeys(
                ids, self.client(tenant_id).is_allowed(request_for(username, IAMMeta.FUNCTION_VIEW_ACTION))
            )
        decisions = self.client(tenant_id).batch_is_allowed(
            request_for(username, action), [[sdk_resource(r)] for r in resources]
        )
        return {rid: decisions.get(rid, False) for rid in ids}

    def scope(self, username, tenant_id, action, resource_type, include_creator, project_id, resource_ids):
        qs, keys = policy_queryset(resource_type, tenant_id)
        if project_id is not None:
            qs = qs.filter(project_id=project_id)
        if resource_ids is not None:
            qs = qs.filter(id__in=resource_ids)
        if action == IAMMeta.FUNCTION_TASK_VIEW_ACTION:
            if not self.client(tenant_id).is_allowed(request_for(username, IAMMeta.FUNCTION_VIEW_ACTION)):
                return AuthorizedScope.empty()
        elif action in PROJECT_ACTIONS:
            return AuthorizedScope.empty()
        else:
            condition = self.client(tenant_id).make_filter(request_for(username, action), key_mapping=keys)
            if condition is None:
                return AuthorizedScope.empty()
            qs = qs.filter(condition)
        return AuthorizedScope(values={}, querysets={resource_type: qs})


def application_for(checks):
    """Let the applicant select any unspecified dimension of a V3 pair."""
    from gcloud.iam_auth.presentation import serialize_missing_permissions

    # The SDK posts plain JSON. Resolve lazy translations just as the 7.2 browser round trip did.
    data = json.loads(json.dumps(serialize_missing_permissions(checks), cls=DjangoJSONEncoder))
    for action in data["actions"]:
        if action["id"] in COMMON_FLOW_PROJECT_ACTION_PAIRS:
            related = action["related_resource_types"]
            for kind in ("common_flow", "project"):
                if not any(item["type"] == kind for item in related):
                    related.append({"type": kind, "system_id": settings.BK_IAM_SYSTEM_ID, "instances": []})
    return data
