"""V4 RBAC decisions, including local creator permissions and ancestor scopes."""

from gcloud.iam_auth.backends import PermissionBackend
from gcloud.iam_auth.client import IAMV4Client
from gcloud.iam_auth.conf import ACTION_RESOURCE_TYPES, COMMON_FLOW_PROJECT_ACTION_PAIRS, RESOURCES_BY_ID, IAMMeta
from gcloud.iam_auth.creator import creator_action_allowed
from gcloud.iam_auth.models import Subject
from gcloud.iam_auth.types import PermissionCheck


class V4Backend(PermissionBackend):
    local_creator = True
    project_detail_alternatives = True
    project_level_records = False
    task_status_requires_task_view = True
    common_create_requires_project = False
    function_list_action = IAMMeta.FUNCTION_TASK_VIEW_ACTION
    project_level_app_list = False

    @staticmethod
    def has_common_flow_management_access(username, tenant_id):
        from gcloud.iam_auth.scope_resolver import ScopeResolver

        resolver = ScopeResolver()
        actions = (IAMMeta.COMMON_FLOW_VIEW_ACTION, IAMMeta.COMMON_FLOW_EDIT_ACTION, IAMMeta.COMMON_FLOW_DELETE_ACTION)
        return any(
            resolver.authorized_scope(username, tenant_id, action_id).exists(IAMMeta.COMMON_FLOW_RESOURCE)
            for action_id in actions
        )

    def __init__(self, client=None):
        self.client = client or IAMV4Client()

    @staticmethod
    def transfer_check(task):
        from gcloud.iam_auth.res_factory import resources_for_task_obj

        return PermissionCheck(IAMMeta.TASK_CLAIM_ACTION, resources_for_task_obj(task)[0])

    @staticmethod
    def apply_url(tenant_id, username, *, checks=None, external=None):
        from gcloud.iam_auth.apply_service import v4_apply_url

        return v4_apply_url(tenant_id, checks=checks, external=external)

    @staticmethod
    def common_flow_decisions(username, tenant_id, actions, resources_list, project):
        from gcloud.iam_auth.service import PermissionService
        from gcloud.iam_auth.utils import get_resources_allowed_actions_for_user

        result = get_resources_allowed_actions_for_user(
            username,
            IAMMeta.SYSTEM_ID,
            actions,
            resources_list,
            tenant_id,
        )
        service = PermissionService()
        for common_action, project_action in COMMON_FLOW_PROJECT_ACTION_PAIRS.items():
            if common_action not in actions:
                continue
            project_decisions = service.allowed_actions(
                username,
                tenant_id,
                [project_action, IAMMeta.PROJECT_VIEW_ACTION],
                project,
            )
            project_allowed = all(project_decisions.values())
            for decisions in result.values():
                decisions[common_action] = decisions.get(common_action, False) and project_allowed
                decisions[project_action] = project_decisions[project_action]
                decisions[IAMMeta.PROJECT_VIEW_ACTION] = project_decisions[IAMMeta.PROJECT_VIEW_ACTION]
        return result

    def scope(self, username, tenant_id, action_id, resource_type, include_creator, project_id, resource_ids):
        from gcloud.iam_auth.scope_resolver import V4ScopeResolver

        return V4ScopeResolver(self.client).resolve(
            username, tenant_id, action_id, resource_type, include_creator, project_id, resource_ids
        )

    def allowed(self, username, tenant_id, check):
        if creator_action_allowed(username, check.action_id, check.resource):
            return True
        subject = Subject("user", username)
        allowed = self.client.direct_auth(tenant_id, subject, check.action_id, check.resource)
        if allowed or check.resource is None:
            return allowed
        return str(check.resource.id) in self._scope_allowed_resource_ids(
            username, tenant_id, check.action_id, [check.resource]
        )

    def _scope_allowed_resource_ids(self, username, tenant_id, action_id, resources):
        """Resolve supported top-level scopes when point authorization misses them."""

        from gcloud.iam_auth.scope_resolver import ScopeResolver

        resources = list(resources)
        if not resources:
            return set()
        resource_type = ACTION_RESOURCE_TYPES[action_id]
        if RESOURCES_BY_ID[resource_type]["parent_id"] is not None:
            # V4 relation/authorized-resources rejects child-resource actions.
            # The auth/ endpoint infers resource type from action_id; passing a
            # parent ID would check a different child object. Fail closed.
            return set()
        resource_ids = {str(resource.id) for resource in resources}
        scope = ScopeResolver(self.client).authorized_scope(username, tenant_id, action_id, include_creator=False)
        queryset = scope.queryset(resource_type)
        if queryset is not None:
            return {
                str(resource_id) for resource_id in queryset.filter(id__in=resource_ids).values_list("id", flat=True)
            }
        return resource_ids & {str(resource_id) for resource_id in scope.ids(resource_type)}

    def allowed_actions(self, username, tenant_id, action_ids, resource):
        creator_actions = {
            action_id for action_id in action_ids if creator_action_allowed(username, action_id, resource)
        }
        remote_actions = [action_id for action_id in action_ids if action_id not in creator_actions]
        decisions = (
            self.client.direct_auth_by_actions(tenant_id, Subject("user", username), remote_actions, resource)
            if remote_actions
            else {}
        )
        for action_id in remote_actions:
            if not decisions[action_id] and resource is not None:
                decisions[action_id] = str(resource.id) in self._scope_allowed_resource_ids(
                    username, tenant_id, action_id, [resource]
                )
        return {action_id: action_id in creator_actions or decisions[action_id] for action_id in action_ids}

    def allowed_resources(self, username, tenant_id, action_id, resources):
        creator_resource_ids = {
            str(resource.id) for resource in resources if creator_action_allowed(username, action_id, resource)
        }
        remote_resources = [resource for resource in resources if str(resource.id) not in creator_resource_ids]
        decisions = (
            self.client.direct_auth_by_resources(tenant_id, Subject("user", username), action_id, remote_resources)
            if remote_resources
            else {}
        )
        denied_resources = [resource for resource in remote_resources if not decisions[str(resource.id)]]
        for resource_id in self._scope_allowed_resource_ids(username, tenant_id, action_id, denied_resources):
            decisions[resource_id] = True
        return {
            str(resource.id): str(resource.id) in creator_resource_ids or decisions[str(resource.id)]
            for resource in resources
        }
