from collections import OrderedDict

from django.conf import settings

from gcloud.iam_auth.api_v4.resources import GenerateApplyURLResource
from gcloud.iam_auth.backends import backend_class
from gcloud.iam_auth.client import _api_request
from gcloud.iam_auth.conf import ACTION_RESOURCE_TYPES, COMMON_FLOW_PROJECT_ACTION_PAIRS
from gcloud.iam_auth.exceptions import IAMV4ProtocolError
from gcloud.iam_auth.payloads import resource_to_v4_apply
from gcloud.iam_auth.service import validate_check, validate_identity, validate_local_resource
from gcloud.iam_auth.types import PermissionCheck


def _resource_from_id(resource_type, resource_id, tenant_id):
    from gcloud.iam_auth.res_factory import resources_for_type

    resources = resources_for_type(resource_type, resource_id, tenant_id)
    if len(resources) != 1:
        from gcloud.iam_auth.exceptions import IAMResourceNotFound

        raise IAMResourceNotFound(resource_type, resource_id)
    return resources[0]


def checks_from_simple_payload(action_id, resources, tenant_id):
    expected_type = ACTION_RESOURCE_TYPES.get(action_id)
    if action_id not in ACTION_RESOURCE_TYPES:
        raise IAMV4ProtocolError("unknown action id")
    if expected_type is None:
        if resources:
            raise IAMV4ProtocolError("system action must not contain resources")
        return [PermissionCheck(action_id)]
    paired_action_id = COMMON_FLOW_PROJECT_ACTION_PAIRS.get(action_id)
    if paired_action_id:
        paired_actions = (
            (action_id, expected_type),
            (paired_action_id, ACTION_RESOURCE_TYPES[paired_action_id]),
        )
        if not isinstance(resources, list) or len(resources) != len(paired_actions):
            raise IAMV4ProtocolError("paired resource action requires one resource of each type")
        resources_by_type = {}
        for submitted in resources:
            if not isinstance(submitted, dict) or submitted.get("type") in resources_by_type:
                raise IAMV4ProtocolError("paired action resources are invalid")
            resources_by_type[submitted.get("type")] = submitted
        if set(resources_by_type) != {resource_type for _, resource_type in paired_actions}:
            raise IAMV4ProtocolError("action resource type mismatch")
        return [
            PermissionCheck(
                check_action_id,
                _resource_from_id(resource_type, resources_by_type[resource_type].get("id"), tenant_id),
            )
            for check_action_id, resource_type in paired_actions
        ]
    if not isinstance(resources, list) or len(resources) != 1:
        raise IAMV4ProtocolError("resource action requires exactly one resource")
    submitted = resources[0]
    if not isinstance(submitted, dict) or submitted.get("type") != expected_type:
        raise IAMV4ProtocolError("action resource type mismatch")
    return [PermissionCheck(action_id, _resource_from_id(expected_type, submitted.get("id"), tenant_id))]


def checks_from_permission_payload(application, tenant_id):
    if not isinstance(application, dict) or not isinstance(application.get("actions"), list):
        raise IAMV4ProtocolError("permission payload is invalid")
    checks = []
    for action in application["actions"]:
        if not isinstance(action, dict):
            raise IAMV4ProtocolError("permission action is invalid")
        action_id = action.get("id")
        if action_id not in ACTION_RESOURCE_TYPES:
            raise IAMV4ProtocolError("unknown action id")
        related_types = action.get("related_resource_types", [])
        if not isinstance(related_types, list):
            raise IAMV4ProtocolError("related resource types must be a list")
        # 7.2 sends both types under one common-flow action. Normalize to
        # the same two typed checks as the current UI before resolving IDs.
        paired = (
            COMMON_FLOW_PROJECT_ACTION_PAIRS.get(action_id) if backend_class().common_create_requires_project else None
        )
        resources_by_action = {action_id: []}
        for related in related_types:
            if not isinstance(related, dict):
                raise IAMV4ProtocolError("invalid related resource type")
            target = paired if paired and related.get("type") == "project" else action_id
            kind = ACTION_RESOURCE_TYPES[target]
            if not kind or related.get("type") != kind:
                raise IAMV4ProtocolError("action resource type mismatch")
            submitted = resources_by_action.setdefault(target, [])
            instances = related.get("instances", [])
            if not isinstance(instances, list):
                raise IAMV4ProtocolError("resource instances must be a list")
            for chain in instances:
                if (
                    not isinstance(chain, list)
                    or not chain
                    or not isinstance(chain[-1], dict)
                    or chain[-1].get("type", kind) != kind
                ):
                    raise IAMV4ProtocolError("resource instance chain is invalid")
                submitted.append(chain[-1])
        for target, resources in resources_by_action.items():
            if not resources:
                checks.append(PermissionCheck(target))
            else:
                checks.extend(
                    PermissionCheck(target, _resource_from_id(ACTION_RESOURCE_TYPES[target], item.get("id"), tenant_id))
                    for item in resources
                )
    if not checks:
        raise IAMV4ProtocolError("permission payload is empty")
    return checks


# JOB actions may reference these CMDB-owned resource types.
JOB_CMDB_RESOURCE_TYPES = frozenset({"biz", "business_set", "tenant_set", "host", "biz_custom_query"})


def permissions_from_external_payload(application):
    """Convert another system's IAM application data to the V4 URL protocol."""
    if not isinstance(application, dict) or not isinstance(application.get("actions"), list):
        raise IAMV4ProtocolError("permission payload is invalid")
    system_id = application.get("system_id")
    if system_id not in ("bk_job", "bk_cmdb"):
        raise IAMV4ProtocolError("external permission system is invalid")

    permissions = OrderedDict()
    for action in application["actions"]:
        if not isinstance(action, dict) or not isinstance(action.get("id"), str) or not action["id"]:
            raise IAMV4ProtocolError("permission action is invalid")
        item = permissions.setdefault(action["id"], {"action_id": action["id"]})
        related_types = action.get("related_resource_types", [])
        if not isinstance(related_types, list):
            raise IAMV4ProtocolError("related resource types must be a list")
        # CMDB currently supports only business access for explicit business instances.
        if system_id == "bk_cmdb" and (action["id"] != "find_business_resource" or not related_types):
            raise IAMV4ProtocolError("unsupported CMDB permission")
        for related in related_types:
            if not isinstance(related, dict):
                raise IAMV4ProtocolError("permission resource type is invalid")
            resource_type = related.get("type")
            resource_system_id = related.get("system_id")
            # JOB uses CMDB-owned resources for several actions (for example,
            # access_business uses biz and quick_execute_script uses host).
            is_job_cmdb_resource = (
                system_id == "bk_job" and resource_system_id == "bk_cmdb" and resource_type in JOB_CMDB_RESOURCE_TYPES
            )
            if resource_system_id != system_id and not is_job_cmdb_resource:
                raise IAMV4ProtocolError("permission resource system mismatch")
            instances = related.get("instances", [])
            if not isinstance(resource_type, str) or not resource_type or not isinstance(instances, list):
                raise IAMV4ProtocolError("permission resource type is invalid")
            if system_id == "bk_cmdb" and (resource_type != "biz" or not instances):
                raise IAMV4ProtocolError("CMDB business instances are required")
            for chain in instances:
                if (
                    not isinstance(chain, list)
                    or not chain
                    or (system_id == "bk_cmdb" and len(chain) != 1)
                    or not all(
                        isinstance(node, dict)
                        and isinstance(node.get("type"), str)
                        and node["type"]
                        and node.get("id") is not None
                        and str(node["id"])
                        for node in chain
                    )
                    or chain[-1]["type"] != resource_type
                ):
                    raise IAMV4ProtocolError("permission resource instance chain is invalid")
                resource = {"type": resource_type, "id": str(chain[-1]["id"])}
                if len(chain) > 1:
                    resource["ancestors"] = [{"type": node["type"], "id": str(node["id"])} for node in chain[:-1]]
                item.setdefault("resources", []).append(resource)
    if not permissions:
        raise IAMV4ProtocolError("permission payload is empty")
    return system_id, list(permissions.values())


class ApplyService:
    def build_permissions(self, checks, tenant_id):
        grouped = OrderedDict()
        seen = set()
        for check in checks:
            if not isinstance(check, PermissionCheck):
                raise IAMV4ProtocolError("invalid permission check")
            expected_type = ACTION_RESOURCE_TYPES.get(check.action_id)
            if check.action_id not in ACTION_RESOURCE_TYPES:
                raise IAMV4ProtocolError("unknown action id")
            if check.resource is not None:
                validate_check(check)
                validate_local_resource(check, tenant_id)
            elif expected_type is None:
                validate_check(check)
            key = (
                check.action_id,
                check.resource.type if check.resource else None,
                str(check.resource.id) if check.resource else None,
            )
            if key in seen:
                continue
            seen.add(key)
            item = grouped.setdefault(check.action_id, {"action_id": check.action_id})
            if check.resource is not None:
                item.setdefault("resources", []).append(resource_to_v4_apply(check.resource))
        permissions = list(grouped.values())
        if not permissions:
            raise IAMV4ProtocolError("at least one permission is required")
        return permissions

    def generate_external_url(self, tenant_id, application, username=None):
        validate_identity("apply-url", tenant_id)
        return backend_class().apply_url(tenant_id, username or settings.SYSTEM_USE_API_ACCOUNT, external=application)

    def generate_url(self, tenant_id, checks, username=None):
        validate_identity("apply-url", tenant_id)
        return backend_class().apply_url(tenant_id, username or settings.SYSTEM_USE_API_ACCOUNT, checks=checks)


def v4_apply_url(tenant_id, *, checks=None, external=None):
    if external is not None:
        system_id, permissions = permissions_from_external_payload(external)
    else:
        system_id, permissions = settings.BK_IAM_SYSTEM_ID, ApplyService().build_permissions(checks, tenant_id)
    data = _api_request(
        GenerateApplyURLResource(), {"tenant_id": tenant_id, "system_id": system_id, "permissions": permissions}
    )
    url = data.get("url") if isinstance(data, dict) else None
    if not isinstance(url, str) or not url:
        raise IAMV4ProtocolError("apply URL response missing data.url")
    return url
