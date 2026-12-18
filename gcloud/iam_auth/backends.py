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
    management_actions: tuple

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
    @abstractmethod
    def common_flow_decisions(username, tenant_id, actions, resources_list, project):
        raise NotImplementedError
