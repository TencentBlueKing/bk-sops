"""IAM V3 adapter for an existing, single-tenant bk-sops installation."""

from django.conf import settings
from django.db.models import CharField, Value
from django.db.models.functions import Cast, Concat
from iam import IAM, Action, Request, Resource, Subject

from gcloud.iam_auth.backends import PermissionBackend
from gcloud.iam_auth.conf import COMMON_FLOW_PROJECT_ACTION_PAIRS, IAMMeta
from gcloud.iam_auth.exceptions import IAMV4ProtocolError, IAMV4Unavailable
from gcloud.iam_auth.repository import local_resource_queryset
from gcloud.iam_auth.types import AuthorizedScope, PermissionCheck

PROJECT_ACTIONS = {v: k for k, v in COMMON_FLOW_PROJECT_ACTION_PAIRS.items()}


def client_for(tenant_id):
    if settings.IAM_VERSION != "v3" or tenant_id != "default":
        raise IAMV4ProtocolError("IAM V3 requires the single default tenant")
    # BK_IAM_SKIP only controls registration. Never construct DummyIAM.
    return IAM(
        settings.IAM_V3_APP_CODE,
        settings.IAM_V3_APP_SECRET,
        bk_apigateway_url=settings.IAM_V3_GATEWAY,
        bk_iam_host=settings.IAM_V3_INNER_HOST,
        bk_paas_host=settings.BK_PAAS_ESB_HOST,
    )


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
    if spec.parent_field:
        qs = qs.annotate(iam_path=Concat(Value("/project,"), Cast("project_id", CharField()), Value("/")))
        keys["_bk_iam_path_"] = "iam_path"
    if resource_type == "task":
        keys["type"] = "flow_type"
    return qs, {f"{resource_type}.{name}": field for name, field in keys.items()}


class V3Backend(PermissionBackend):
    local_creator = False
    project_detail_alternatives = False
    project_level_records = True
    task_status_requires_task_view = False
    common_create_requires_project = True
    function_list_action = IAMMeta.FUNCTION_VIEW_ACTION
    management_actions = (IAMMeta.COMMON_FLOW_EDIT_ACTION, IAMMeta.COMMON_FLOW_DELETE_ACTION)

    @staticmethod
    def transfer_check(task):
        return PermissionCheck(IAMMeta.FUNCTION_VIEW_ACTION)

    @staticmethod
    def apply_url(tenant_id, username, *, checks=None, external=None):
        if external is not None:
            from gcloud.iam_auth.apply_service import permissions_from_external_payload

            permissions_from_external_payload(external)
            application = external
        else:
            application = application_for(checks)
        ok, _, url = client_for(tenant_id).get_apply_url(application, bk_username=username)
        if not ok or not isinstance(url, str) or not url:
            raise IAMV4Unavailable("IAM V3 apply URL unavailable")
        return url

    @staticmethod
    def common_flow_decisions(username, tenant_id, actions, resources_list, project):
        """V3 batch_is_allowed supports one type only. Evaluate the SDK policy
        for each pair, without making one network request per template.
        """
        from iam.eval.object import ObjectSet

        client = client_for(tenant_id)
        result = {str(r.id): {} for r, in resources_list}
        for action in actions:
            policy = client.make_filter(request_for(username, action), converter_class=PolicyExpression)
            for (flow,) in resources_list:
                objects = ObjectSet()
                objects.add_object(flow.type, dict(flow.attribute, id=str(flow.id)))
                if action in COMMON_FLOW_PROJECT_ACTION_PAIRS:
                    objects.add_object(project.type, dict(project.attribute, id=str(project.id)))
                allowed = bool(policy and policy.eval(objects))
                decisions = result[str(flow.id)]
                decisions[action] = allowed
                if action in COMMON_FLOW_PROJECT_ACTION_PAIRS:
                    # Keep the UI contract. These flags describe this specific pair only.
                    decisions[COMMON_FLOW_PROJECT_ACTION_PAIRS[action]] = allowed
        if any(action in COMMON_FLOW_PROJECT_ACTION_PAIRS for action in actions):
            visible = client.is_allowed(request_for(username, IAMMeta.PROJECT_VIEW_ACTION, [project]))
            for row in result.values():
                row[IAMMeta.PROJECT_VIEW_ACTION] = visible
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
    """Translate UI actions back to the V3 single, multi-resource action."""
    from gcloud.iam_auth.presentation import serialize_missing_permissions

    translated = []
    for check in checks:
        if check.action_id == IAMMeta.FUNCTION_TASK_VIEW_ACTION:
            translated.append(PermissionCheck(IAMMeta.FUNCTION_VIEW_ACTION))
        else:
            translated.append(PermissionCheck(PROJECT_ACTIONS.get(check.action_id, check.action_id), check.resource))
    data = serialize_missing_permissions(translated)
    for action in data["actions"]:
        if action["id"] in COMMON_FLOW_PROJECT_ACTION_PAIRS:
            related = action["related_resource_types"]
            for kind in ("common_flow", "project"):
                if not any(item["type"] == kind for item in related):
                    related.append({"type": kind, "system_id": settings.BK_IAM_SYSTEM_ID, "instances": []})
    return data


class PolicyExpression:
    def __init__(self, key_mapping=None):
        pass

    def convert(self, policy):
        from iam.eval.expression import make_expression

        return make_expression(policy)
