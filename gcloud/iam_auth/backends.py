"""The deployment selects one backend. A denial or an error never selects another."""

from abc import ABC, abstractmethod

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from gcloud.iam_auth.types import PermissionCheck


def backend_class():
    if settings.IAM_VERSION == "v3":
        from gcloud.iam_auth.v3 import V3Backend

        return V3Backend
    if settings.IAM_VERSION == "v4":
        from gcloud.iam_auth.v4 import V4Backend

        return V4Backend
    raise ImproperlyConfigured("BKAPP_IAM_VERSION must be v3 or v4")


class PermissionBackend(ABC):
    """Only accept resources already resolved and validated in the caller's tenant."""

    local_creator: bool
    project_detail_alternatives: bool
    project_level_records: bool
    task_status_requires_task_view: bool
    common_create_requires_project: bool
    function_list_action: str
    project_level_app_list: bool

    @staticmethod
    @abstractmethod
    def has_common_flow_management_access(username, tenant_id):
        """Check existing grants after the shared common-flow creation check."""
        raise NotImplementedError

    @staticmethod
    def checks_for_payload(checks):
        """Map internal checks to the actions exposed by this IAM version."""
        return checks

    @classmethod
    def common_create_actions(cls):
        from gcloud.iam_auth.conf import IAMMeta

        actions = [IAMMeta.COMMON_FLOW_CREATE_TASK_ACTION]
        if cls.common_create_requires_project:
            actions.append(IAMMeta.PROJECT_COMMON_CREATE_TASK_ACTION)
        return actions

    @abstractmethod
    def allowed(self, username, tenant_id, check):
        raise NotImplementedError

    @abstractmethod
    def allowed_resources(self, username, tenant_id, action_id, resources):
        raise NotImplementedError

    @abstractmethod
    def scope(self, username, tenant_id, action_id, resource_type, include_creator, project_id, resource_ids):
        raise NotImplementedError

    def allowed_actions(self, username, tenant_id, action_ids, resource):
        return {action: self.allowed(username, tenant_id, PermissionCheck(action, resource)) for action in action_ids}

    def allowed_resource_actions(self, username, tenant_id, action_ids, resources):
        result = {str(resource.id): {} for resource in resources}
        for action_id in action_ids:
            decisions = self.allowed_resources(username, tenant_id, action_id, resources)
            for rid in result:
                result[rid][action_id] = decisions[rid]
        return result

    def all_allowed(self, username, tenant_id, checks):
        # A boolean query can stop at the first denial. Writes still collect all missing permissions.
        return all(self.allowed(username, tenant_id, check) for check in checks)

    def missing(self, username, tenant_id, checks):
        return [check for check in checks if not self.allowed(username, tenant_id, check)]

    @staticmethod
    @abstractmethod
    def transfer_check(task):
        raise NotImplementedError

    @staticmethod
    @abstractmethod
    def apply_url(tenant_id, username, *, checks=None, external=None):
        raise NotImplementedError

    @staticmethod
    def common_flow_list_actions(username, tenant_id, actions, resources_list, project_id):
        """Gateway lists expose only the requested template actions."""
        from gcloud.iam_auth.conf import IAMMeta
        from gcloud.iam_auth.utils import get_resources_allowed_actions_for_user

        # System actions cannot be checked against a V4 template instance.
        actions = [a for a in actions if a != IAMMeta.COMMON_FLOW_CREATE_ACTION]
        return get_resources_allowed_actions_for_user(username, IAMMeta.SYSTEM_ID, actions, resources_list, tenant_id)

    @staticmethod
    @abstractmethod
    def common_flow_decisions(username, tenant_id, actions, resources_list, project):
        raise NotImplementedError
