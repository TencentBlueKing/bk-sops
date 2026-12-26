# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community
Edition) available.
Copyright (C) 2017 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at
http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
import logging

from iam import Action, MultiActionRequest, Request, Resource, Subject
from iam.contrib.http import HTTP_AUTH_FORBIDDEN_CODE
from iam.exceptions import AuthFailedException, MultiAuthFailedException, RawAuthFailedException
from iam.shortcuts import allow_or_raise_auth_failed

from gcloud.core.models import Project

from . import res_factory
from .conf import IAMMeta
from .shortcuts import get_iam_client

logger = logging.getLogger("root")


def get_user_projects(username, tenant_id):
    subject = Subject("user", username)
    action = Action(IAMMeta.PROJECT_VIEW_ACTION)

    request = Request(IAMMeta.SYSTEM_ID, subject, action, [], {})

    key_mapping = {"project.id": "id"}

    iam = get_iam_client(tenant_id)
    filters = iam.make_filter(request, key_mapping=key_mapping)

    if not filters:
        return Project.objects.none()
    # TODO 多租户IAM适配
    return Project.objects.filter(filters).filter(tenant_id=tenant_id)


def get_flow_allowed_actions_for_user(username, actions, flow_id_list, tenant_id):
    resources_list = res_factory.resources_list_for_flows(flow_id_list, tenant_id)

    if not resources_list:
        return {}

    return get_resources_allowed_actions_for_user(
        username,
        IAMMeta.SYSTEM_ID,
        actions,
        res_factory.resources_list_for_flows(flow_id_list, tenant_id),
        tenant_id,
    )


class _CommonFlowResources(list):
    # bk-iam 2.0.3 正常分支遍历 [Resource]，空策略分支却直接读取这组资源的 id。
    # 每组只有一个公共流程，兼容两种访问方式并保留 SDK 的批量鉴权和异常处理。
    @property
    def id(self):
        return self[0].id


def get_common_flow_allowed_actions_for_user(username, actions, common_flow_id_list, tenant_id):
    resources_list = res_factory.resources_list_for_common_flows(common_flow_id_list, tenant_id)

    if not actions or not resources_list:
        return {}

    return get_resources_allowed_actions_for_user(
        username,
        IAMMeta.SYSTEM_ID,
        actions,
        [_CommonFlowResources(group) for group in resources_list],
        tenant_id,
    )


def get_allowed_common_template_ids(
    username, project_id, common_template_ids, common_flow_action, tenant_id, *, for_gateway=False
):
    if not project_id:
        return []
    iam = get_iam_client(tenant_id)
    system = IAMMeta.SYSTEM_ID

    # V3 的批量接口只支持同类资源。网关列表复用同一动作的策略，逐对计算公共流程和项目权限。
    check = getattr(iam, "is_allowed_with_policy_cache", iam.is_allowed) if for_gateway else iam.is_allowed
    allowed_template_ids = []
    for template_id in common_template_ids:
        resource = [
            Resource(system, IAMMeta.COMMON_FLOW_RESOURCE, str(template_id), {}),
            Resource(system, IAMMeta.PROJECT_RESOURCE, str(project_id), {}),
        ]
        try:
            is_allow = check(
                Request(
                    system=system,
                    subject=Subject("user", username),
                    action=common_flow_action,
                    resources=resource,
                    environment=None,
                )
            )
        except Exception as e:
            # 网关要区分 IAM 故障和正常拒绝，Web 列表沿用原有的降级行为。
            if for_gateway:
                raise
            logger.exception(f"[iam_is_allowed]: {e}")
            is_allow = False
        if is_allow:
            allowed_template_ids.append(template_id)

    return allowed_template_ids


def get_gateway_common_flow_allowed_actions(username, actions, common_flow_id_list, project_id, tenant_id):
    paired_actions = (IAMMeta.COMMON_FLOW_CREATE_TASK_ACTION, IAMMeta.COMMON_FLOW_CREATE_PERIODIC_TASK_ACTION)
    result = get_common_flow_allowed_actions_for_user(
        username, [action for action in actions if action not in paired_actions], common_flow_id_list, tenant_id
    )
    for action in paired_actions:
        if action in actions:
            allowed_ids = get_allowed_common_template_ids(
                username, project_id, common_flow_id_list, Action(action), tenant_id, for_gateway=True
            )
            for template_id in allowed_ids:
                result.setdefault(str(template_id), {})[action] = True
    return result


def get_mini_app_allowed_actions_for_user(username, actions, mini_app_id_list, tenant_id):
    resources_list = res_factory.resources_list_for_mini_apps(mini_app_id_list, tenant_id)

    if not resources_list:
        return {}

    return get_resources_allowed_actions_for_user(
        username,
        IAMMeta.SYSTEM_ID,
        actions,
        resources_list,
        tenant_id,
    )


def get_task_allowed_actions_for_user(username, actions, task_id_list, tenant_id):
    resources_list = res_factory.resources_list_for_tasks(task_id_list, tenant_id)

    if not resources_list:
        return {}

    return get_resources_allowed_actions_for_user(username, IAMMeta.SYSTEM_ID, actions, resources_list, tenant_id)


def get_periodic_task_allowed_actions_for_user(username, actions, periodic_task_id_list, tenant_id):
    resources_list = res_factory.resources_list_for_periodic_tasks(periodic_task_id_list, tenant_id)

    if not resources_list:
        return {}

    return get_resources_allowed_actions_for_user(username, IAMMeta.SYSTEM_ID, actions, resources_list, tenant_id)


def get_resources_allowed_actions_for_user(username, system_id, actions, resources_list, tenant_id):
    subject = Subject("user", username)
    actions = [Action(act) for act in actions]
    request = MultiActionRequest(system_id, subject, actions, [], {})

    iam = get_iam_client(tenant_id)
    return iam.batch_resource_multi_actions_allowed(request, resources_list)


def iam_multi_resource_auth_or_raise(username, action, resource_ids, get_resource_func, tenant_id):
    iam = get_iam_client(tenant_id)
    action = Action(action)
    subject = Subject("user", username)
    resource_list = getattr(res_factory, get_resource_func)(resource_ids, tenant_id)
    if not resource_list:
        return
    resource_map = {resource[0].id: resource for resource in resource_list}
    request = Request(IAMMeta.SYSTEM_ID, subject, action, [], {})
    result = iam.batch_is_allowed(request, resource_list)
    if not result:
        raise MultiAuthFailedException(IAMMeta.SYSTEM_ID, subject, action, resource_list)
    not_allowed_list = []
    for tid, allow in result.items():
        if not allow:
            not_allowed_list.append(resource_map[tid])

    if not_allowed_list:
        raise MultiAuthFailedException(IAMMeta.SYSTEM_ID, subject, action, not_allowed_list)


def iam_resource_auth_or_raise(username, action, tenant_id, resource_id=None, get_resource_func=None):
    iam = get_iam_client(tenant_id)
    action = Action(action)
    subject = Subject("user", username)
    resources = None
    if get_resource_func:
        resources = getattr(res_factory, get_resource_func)(resource_id, tenant_id)
    request = Request(IAMMeta.SYSTEM_ID, subject, action, resources or [], {})
    if not iam.is_allowed(request):
        raise AuthFailedException(IAMMeta.SYSTEM_ID, subject, action, resources or [])


def check_project_or_admin_view_action_for_user(project_id, username, tenant_id):
    iam = get_iam_client(tenant_id)
    action = Action(IAMMeta.PROJECT_VIEW_ACTION) if project_id else Action(IAMMeta.ADMIN_VIEW_ACTION)
    resources = res_factory.resources_for_project(project_id, tenant_id) if project_id else []
    allow_or_raise_auth_failed(
        iam=iam,
        system=IAMMeta.SYSTEM_ID,
        subject=Subject("user", username),
        action=action,
        resources=resources,
    )


def check_and_raise_raw_auth_fail_exception(result: dict, message=None):
    if result.get("code", 0) == HTTP_AUTH_FORBIDDEN_CODE:
        logger.warning(message or result.get("message", "[check_and_raise_raw_auth_fail_exception]"))
        raise RawAuthFailedException(permissions=result.get("permission", {}))


def get_common_flow_allowed_actions_for_user_and_project(username, actions, common_flow_id_list, project_id, tenant_id):
    resources_list = res_factory.resources_list_for_common_flows_project(common_flow_id_list, project_id, tenant_id)

    if not resources_list:
        return {}

    return get_resources_allowed_actions_for_user(
        username,
        IAMMeta.SYSTEM_ID,
        actions,
        resources_list,
        tenant_id,
    )
