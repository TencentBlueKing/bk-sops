from django.conf import settings

from gcloud.iam_auth.api_v4.resources import (
    BatchCreateActionResource,
    BatchCreateResourceTypeResource,
    BatchCreateRoleResource,
    CreateSystemResource,
    ListActionResource,
    ListResourceTypeResource,
    ListRoleResource,
    RetrieveSystemResource,
    UpdateActionResource,
    UpdateResourceTypeResource,
    UpdateRoleResource,
    UpdateSystemResource,
)
from gcloud.iam_auth.client import _api_request
from gcloud.iam_auth.domains import IAM_V4_CALLBACK_PATH
from gcloud.iam_auth.exceptions import IAMV4ProtocolError
from gcloud.iam_auth.model_validation import load_models, validate_models


def validate_created_ids(data, expected_ids, object_name):
    if not isinstance(data, list) or any(not isinstance(item, str) for item in data):
        raise IAMV4ProtocolError("{} API data must be a list of ids".format(object_name))
    if len(data) != len(set(data)) or set(data) != set(expected_ids):
        raise IAMV4ProtocolError("{} API response is incomplete".format(object_name))


def _list_model_objects(resource, params, object_name):
    """Read every page before deciding which objects are missing."""
    page_size = 100
    page = 1
    total = None
    rows = {}
    while True:
        data = _api_request(resource(), {**params, "page": page, "page_size": page_size})
        if (
            not isinstance(data, dict)
            or type(data.get("count")) is not int
            or not isinstance(data.get("results"), list)
        ):
            raise IAMV4ProtocolError(f"{object_name} list API returned an invalid response")
        if total is None:
            total = data["count"]
        if data["count"] != total or len(data["results"]) != min(page_size, total - len(rows)):
            raise IAMV4ProtocolError(f"{object_name} list API returned an inconsistent page")
        for row in data["results"]:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] in rows:
                raise IAMV4ProtocolError(f"{object_name} list API returned an invalid row")
            rows[row["id"]] = row
        if len(rows) == total:
            return rows
        page += 1


def _create_system(tenant_id, desired):
    if not desired.get("managers"):
        raise IAMV4ProtocolError("system managers are required when creating an IAM system")
    payload = dict(desired)
    payload["tenant_id"] = tenant_id
    data = _api_request(CreateSystemResource(), payload)
    if not isinstance(data, dict) or data.get("id") != desired["id"]:
        raise IAMV4ProtocolError("system API response does not match the requested system")
    return "created"


def _create_missing(params, create_resource, key, desired, current):
    missing = [item for item in desired if item["id"] not in current]
    if missing:
        data = _api_request(create_resource(), {**params, key: missing})
        validate_created_ids(data, [item["id"] for item in missing], key)


def _sync_system(tenant_id, desired):
    current = _api_request(
        RetrieveSystemResource(),
        {"tenant_id": tenant_id, "system_id": desired["id"]},
        allow_not_found=True,
    )
    if current is None:
        return _create_system(tenant_id, desired)
    if not isinstance(current, dict) or current.get("id") != desired["id"]:
        raise IAMV4ProtocolError("system retrieve API returned an invalid response")
    payload = {key: desired[key] for key in ("name", "description", "clients", "callback_url")}
    # Leave existing IAM managers alone unless the deployment config sets them.
    if "managers" in desired:
        payload["managers"] = desired["managers"]
    if any(current.get(key) != value for key, value in payload.items()):
        payload.update({"tenant_id": tenant_id, "system_id": desired["id"]})
        _api_request(UpdateSystemResource(), payload)
        return "updated"
    return "unchanged"


def _sync_resource_types(tenant_id, system_id, desired):
    params = {"tenant_id": tenant_id, "system_id": system_id}
    current = _list_model_objects(ListResourceTypeResource, params, "resource_types")
    _create_missing(params, BatchCreateResourceTypeResource, "resource_types", desired, current)
    for item in desired:
        existing = current.get(item["id"])
        if existing is None:
            continue
        changes = {key: item[key] for key in ("name", "ancestors") if existing.get(key) != item[key]}
        if changes:
            changes.update({"tenant_id": tenant_id, "system_id": system_id, "resource_type_id": item["id"]})
            _api_request(UpdateResourceTypeResource(), changes)


def _sync_actions(tenant_id, system_id, desired):
    params = {"tenant_id": tenant_id, "system_id": system_id}
    current = _list_model_objects(ListActionResource, params, "actions")
    _create_missing(params, BatchCreateActionResource, "actions", desired, current)
    for item in desired:
        existing = current.get(item["id"])
        if existing is None:
            continue
        if (existing.get("resource_type_id") or "") != item["resource_type_id"]:
            raise IAMV4ProtocolError("action resource_type_id cannot be updated: {}".format(item["id"]))
        if existing.get("name") != item["name"]:
            _api_request(
                UpdateActionResource(),
                {
                    "tenant_id": tenant_id,
                    "system_id": system_id,
                    "action_id": item["id"],
                    "name": item["name"],
                },
            )


def _role_action_bindings(role):
    actions = role.get("actions")
    if not isinstance(actions, list):
        raise IAMV4ProtocolError("role actions must be a list: {}".format(role.get("id", "")))
    bindings = []
    for action in actions:
        if not isinstance(action, dict) or not isinstance(action.get("id"), str):
            raise IAMV4ProtocolError("role action is invalid: {}".format(role.get("id", "")))
        bindings.append((action["id"], action.get("resource_type_id") or ""))
    if len(bindings) != len(set(bindings)):
        raise IAMV4ProtocolError("role actions contain duplicates: {}".format(role.get("id", "")))
    return set(bindings)


def _sync_roles(tenant_id, system_id, desired):
    params = {"tenant_id": tenant_id, "system_id": system_id}
    current = _list_model_objects(ListRoleResource, params, "roles")
    _create_missing(params, BatchCreateRoleResource, "roles", desired, current)
    for item in desired:
        existing = current.get(item["id"])
        if existing is None:
            continue
        if _role_action_bindings(existing) != _role_action_bindings(item):
            raise IAMV4ProtocolError("role actions cannot be updated: {}".format(item["id"]))
        changes = {
            key: item.get(key, "") for key in ("name", "description") if existing.get(key, "") != item.get(key, "")
        }
        if changes:
            changes.update({"tenant_id": tenant_id, "system_id": system_id, "role_id": item["id"]})
            _api_request(UpdateRoleResource(), changes)


def register_roles(tenant_id):
    """Validate and idempotently synchronize IAM V4 roles through the gateway."""

    model, roles = load_models()
    validate_models(model, roles)
    _sync_roles(tenant_id, settings.BK_IAM_SYSTEM_ID, roles)
    return {"roles": len(roles)}


def ensure_switch_model(tenant_id):
    """Only fill missing objects and migrate our own direct V4 callback."""
    model, roles = load_models()
    validate_models(model, roles)
    system = model["system"]
    params = {"tenant_id": tenant_id, "system_id": system["id"]}
    callback_update = None
    current = _api_request(RetrieveSystemResource(), params, allow_not_found=True)
    if current is None:
        _create_system(tenant_id, system)
    else:
        if not isinstance(current, dict) or current.get("id") != system["id"]:
            raise IAMV4ProtocolError("invalid IAM V4 system")
        clients = current.get("clients")
        if not isinstance(clients, list) or not all(client in clients for client in system["clients"]):
            raise IAMV4ProtocolError("IAM V4 system clients do not include this application")
        if current.get("callback_url") != system["callback_url"]:
            # 只迁移本环境原来登记的直连地址，保留 IAM 侧名称、描述、客户端和管理员。
            host = settings.BK_IAM_RESOURCE_API_HOST.rstrip("/")
            if not host or current.get("callback_url") != host + IAM_V4_CALLBACK_PATH:
                raise IAMV4ProtocolError("IAM V4 callback_url mismatch")
            if not current.get("name"):
                raise IAMV4ProtocolError("IAM V4 system name is missing")
            callback_update = {
                **params,
                "name": current["name"],
                "description": current.get("description", ""),
                "clients": clients,
                "callback_url": system["callback_url"],
            }
            if "managers" in current:
                callback_update["managers"] = current["managers"]

    # Check all bindings before writing. A role conflict must not leave new resources behind.
    pending = []
    for resource, create_resource, key, expected, binding in (
        (
            ListResourceTypeResource,
            BatchCreateResourceTypeResource,
            "resource_types",
            model["resource_types"],
            lambda row: row.get("ancestors"),
        ),
        (
            ListActionResource,
            BatchCreateActionResource,
            "actions",
            model["actions"],
            lambda row: row.get("resource_type_id") or "",
        ),
        (ListRoleResource, BatchCreateRoleResource, "roles", roles, _role_action_bindings),
    ):
        rows = _list_model_objects(resource, params, key)
        for item in expected:
            actual = rows.get(item["id"])
            if actual is not None and binding(actual) != binding(item):
                raise IAMV4ProtocolError(f"IAM V4 {key} binding mismatch: {item['id']}")
        pending.append((create_resource, key, expected, rows))

    for create_resource, key, expected, rows in pending:
        _create_missing(params, create_resource, key, expected, rows)
    if callback_update:
        _api_request(UpdateSystemResource(), callback_update)


def register_base_model(tenant_id):
    """Register the complete V4 model exclusively through the IAM API gateway."""

    model, roles = load_models()
    validate_models(model, roles)
    system = model["system"]
    system_status = _sync_system(tenant_id, system)
    resource_types = model["resource_types"]
    _sync_resource_types(tenant_id, settings.BK_IAM_SYSTEM_ID, resource_types)
    actions = model["actions"]
    _sync_actions(tenant_id, settings.BK_IAM_SYSTEM_ID, actions)
    _sync_roles(tenant_id, settings.BK_IAM_SYSTEM_ID, roles)
    return {
        "systems": 1,
        "system_status": system_status,
        "resources": len(resource_types),
        "actions": len(actions),
        "roles": len(roles),
    }
