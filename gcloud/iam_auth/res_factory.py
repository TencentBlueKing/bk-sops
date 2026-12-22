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

from gcloud.clocked_task.models import ClockedTask
from gcloud.common_template.models import CommonTemplate
from gcloud.contrib.appmaker.models import AppMaker
from gcloud.core.models import Project
from gcloud.iam_auth import IAMMeta
from gcloud.iam_auth.models import Resource
from gcloud.periodictask.models import PeriodicTask
from gcloud.taskflow3.models import TaskFlowInstance
from gcloud.tasktmpl3.models import TaskTemplate

# flow


def resources_for_flow(flow_id, tenant_id):
    template_info = (
        TaskTemplate.objects.filter(id=flow_id, project__tenant_id=tenant_id, is_deleted=False)
        .values("pipeline_template__creator", "pipeline_template__name", "project_id")
        .first()
    )

    return (
        [
            Resource(
                IAMMeta.SYSTEM_ID,
                IAMMeta.FLOW_RESOURCE,
                str(flow_id),
                {
                    "iam_resource_owner": template_info["pipeline_template__creator"],
                    "_bk_iam_path_": "/project,{}/".format(template_info["project_id"]),
                    "name": template_info["pipeline_template__name"],
                },
            )
        ]
        if template_info
        else []
    )


def resources_for_flow_obj(flow_obj, tenant_id=None):
    return [
        Resource(
            IAMMeta.SYSTEM_ID,
            IAMMeta.FLOW_RESOURCE,
            str(flow_obj.id),
            {
                "iam_resource_owner": flow_obj.creator,
                "_bk_iam_path_": "/project,{}/".format(flow_obj.project_id),
                "name": flow_obj.name,
            },
        )
    ]


def resources_list_for_flows(flow_id_list, tenant_id):
    qs = TaskTemplate.objects.filter(id__in=flow_id_list, project__tenant_id=tenant_id, is_deleted=False).values(
        "id", "pipeline_template__creator", "pipeline_template__name", "project_id"
    )

    return [
        [
            Resource(
                IAMMeta.SYSTEM_ID,
                IAMMeta.FLOW_RESOURCE,
                str(value["id"]),
                {
                    "iam_resource_owner": value["pipeline_template__creator"],
                    "_bk_iam_path_": "/project,{}/".format(value["project_id"]),
                    "name": value["pipeline_template__name"],
                },
            )
        ]
        for value in qs
    ]


# project


def resources_for_project(project_id, tenant_id):
    project = Project.objects.filter(id=project_id, tenant_id=tenant_id, is_disable=False).first()
    return (
        [Resource(IAMMeta.SYSTEM_ID, IAMMeta.PROJECT_RESOURCE, str(project_id), {"name": project.name})]
        if project
        else []
    )


def resources_for_project_obj(project_obj, tenant_id=None):
    return [Resource(IAMMeta.SYSTEM_ID, IAMMeta.PROJECT_RESOURCE, str(project_obj.id), {"name": project_obj.name})]


# task


def resources_for_task(task_id, tenant_id):
    task_info = (
        TaskFlowInstance.objects.filter(id=task_id, project__tenant_id=tenant_id, is_deleted=False)
        .values("pipeline_instance__creator", "pipeline_instance__name", "project_id", "flow_type")
        .first()
    )

    return (
        [
            Resource(
                IAMMeta.SYSTEM_ID,
                IAMMeta.TASK_RESOURCE,
                str(task_id),
                {
                    "iam_resource_owner": task_info["pipeline_instance__creator"],
                    "_bk_iam_path_": "/project,{}/".format(task_info["project_id"]),
                    "name": task_info["pipeline_instance__name"],
                    "type": task_info["flow_type"],
                },
            )
        ]
        if task_info
        else []
    )


def resources_for_task_obj(task_obj, tenant_id=None):
    return [
        Resource(
            IAMMeta.SYSTEM_ID,
            IAMMeta.TASK_RESOURCE,
            str(task_obj.id),
            {
                "iam_resource_owner": task_obj.creator,
                "_bk_iam_path_": "/project,{}/".format(task_obj.project_id),
                "name": task_obj.name,
                "type": task_obj.flow_type,
            },
        )
    ]


def resources_list_for_tasks(task_id_list, tenant_id):
    qs = TaskFlowInstance.objects.filter(id__in=task_id_list, project__tenant_id=tenant_id, is_deleted=False).values(
        "id", "pipeline_instance__creator", "pipeline_instance__name", "project_id", "flow_type"
    )

    return [
        [
            Resource(
                IAMMeta.SYSTEM_ID,
                IAMMeta.TASK_RESOURCE,
                str(task_info["id"]),
                {
                    "iam_resource_owner": task_info["pipeline_instance__creator"],
                    "_bk_iam_path_": "/project,{}/".format(task_info["project_id"]),
                    "name": task_info["pipeline_instance__name"],
                    "type": task_info["flow_type"],
                },
            )
        ]
        for task_info in qs
    ]


# periodic_task


def resources_for_periodic_task(task_id, tenant_id):
    # The pipeline task's creator can change when the schedule is edited.
    task_info = (
        PeriodicTask.objects.filter(id=task_id, project__tenant_id=tenant_id)
        .values("creator", "task__name", "project_id")
        .first()
    )
    return (
        [
            Resource(
                IAMMeta.SYSTEM_ID,
                IAMMeta.PERIODIC_TASK_RESOURCE,
                str(task_id),
                {
                    "iam_resource_owner": task_info["creator"],
                    "_bk_iam_path_": "/project,{}/".format(task_info["project_id"]),
                    "name": task_info["task__name"],
                },
            )
        ]
        if task_info
        else []
    )


def resources_for_periodic_task_obj(task_obj, tenant_id=None):
    return [
        Resource(
            IAMMeta.SYSTEM_ID,
            IAMMeta.PERIODIC_TASK_RESOURCE,
            str(task_obj.id),
            {
                "iam_resource_owner": task_obj.creator,
                "_bk_iam_path_": "/project,{}/".format(task_obj.project_id),
                "name": task_obj.name,
            },
        )
    ]


def resources_list_for_periodic_tasks(task_id_list, tenant_id):
    qs = PeriodicTask.objects.filter(id__in=task_id_list, project__tenant_id=tenant_id).values(
        "id", "creator", "task__name", "project_id"
    )

    return [
        [
            Resource(
                IAMMeta.SYSTEM_ID,
                IAMMeta.PERIODIC_TASK_RESOURCE,
                str(task_info["id"]),
                {
                    "iam_resource_owner": task_info["creator"],
                    "_bk_iam_path_": "/project,{}/".format(task_info["project_id"]),
                    "name": task_info["task__name"],
                },
            )
        ]
        for task_info in qs
    ]


# clocked_task


def resources_for_clocked_task(clocked_task_id, tenant_id):
    project_ids = list(Project.objects.filter(tenant_id=tenant_id, is_disable=False).values_list("id", flat=True))
    task_info = (
        ClockedTask.objects.filter(id=clocked_task_id, project_id__in=project_ids)
        .values("creator", "task_name", "project_id")
        .first()
    )
    return (
        [
            Resource(
                IAMMeta.SYSTEM_ID,
                IAMMeta.CLOCKED_TASK_RESOURCE,
                str(clocked_task_id),
                {
                    "iam_resource_owner": task_info["creator"],
                    "_bk_iam_path_": "/project,{}/".format(task_info["project_id"]),
                    "name": task_info["task_name"],
                },
            )
        ]
        if task_info
        else []
    )


def resources_for_clocked_task_obj(task_obj, tenant_id=None):
    return [
        Resource(
            IAMMeta.SYSTEM_ID,
            IAMMeta.CLOCKED_TASK_RESOURCE,
            str(task_obj.id),
            {
                "iam_resource_owner": task_obj.creator,
                "_bk_iam_path_": "/project,{}/".format(task_obj.project_id),
                "name": task_obj.task_name,
            },
        )
    ]


# common flow


def resources_for_common_flow(common_flow_id, tenant_id):
    template_info = (
        CommonTemplate.objects.tenant_filter(tenant_id)
        .filter(id=common_flow_id, is_deleted=False)
        .values("pipeline_template__creator", "pipeline_template__name")
        .first()
    )

    return (
        [
            Resource(
                IAMMeta.SYSTEM_ID,
                IAMMeta.COMMON_FLOW_RESOURCE,
                str(common_flow_id),
                {
                    "iam_resource_owner": template_info["pipeline_template__creator"],
                    "name": template_info["pipeline_template__name"],
                },
            )
        ]
        if template_info
        else []
    )


def resources_for_common_flow_obj(common_flow_obj, tenant_id=None):
    return [
        Resource(
            IAMMeta.SYSTEM_ID,
            IAMMeta.COMMON_FLOW_RESOURCE,
            str(common_flow_obj.id),
            {"iam_resource_owner": common_flow_obj.creator, "name": common_flow_obj.name},
        )
    ]


def resources_list_for_common_flows(common_flow_id_list, tenant_id):
    # 鉴权名单不做租户过滤：跨租户流程进入名单后，由 PermissionService.validate_local_resources
    # 内部仍带 tenant_filter 的 local_resource_queryset 识别并抛 IAMResourceNotFound，实现跨租户越权拦截。
    # tenant_id 参数保留以兼容调用方签名。
    qs = CommonTemplate.objects.filter(id__in=common_flow_id_list, is_deleted=False).values(
        "id", "pipeline_template__creator", "pipeline_template__name"
    )

    return [
        [
            Resource(
                IAMMeta.SYSTEM_ID,
                IAMMeta.COMMON_FLOW_RESOURCE,
                str(value["id"]),
                {"iam_resource_owner": value["pipeline_template__creator"], "name": value["pipeline_template__name"]},
            )
        ]
        for value in qs
    ]


# mini app


def resources_for_mini_app(mini_app_id, tenant_id):
    app = AppMaker.objects.filter(id=mini_app_id, project__tenant_id=tenant_id, is_deleted=False).first()
    return resources_for_mini_app_obj(app) if app else []


def resources_for_mini_app_obj(mini_app_obj, tenant_id=None):
    return [
        Resource(
            IAMMeta.SYSTEM_ID,
            IAMMeta.MINI_APP_RESOURCE,
            str(mini_app_obj.id),
            {
                "iam_resource_owner": mini_app_obj.creator,
                "_bk_iam_path_": "/project,{}/".format(mini_app_obj.project_id),
                "name": mini_app_obj.name,
            },
        )
    ]


def resources_list_for_mini_apps(mini_app_id_list, tenant_id):
    qs = AppMaker.objects.filter(id__in=mini_app_id_list, project__tenant_id=tenant_id, is_deleted=False).values(
        "id", "creator", "project_id"
    )

    return [
        [
            Resource(
                IAMMeta.SYSTEM_ID,
                IAMMeta.MINI_APP_RESOURCE,
                str(value["id"]),
                {"iam_resource_owner": value["creator"], "_bk_iam_path_": "/project,{}/".format(value["project_id"])},
            )
        ]
        for value in qs
    ]


# function task


def resources_for_function_task_obj(task_obj, tenant_id=None):
    return [
        Resource(
            IAMMeta.SYSTEM_ID,
            IAMMeta.TASK_RESOURCE,
            str(task_obj.task_id),
            {
                "iam_resource_owner": task_obj.task.creator,
                "_bk_iam_path_": "/project,{}/".format(task_obj.task.project_id),
                "name": task_obj.task.name,
                "type": task_obj.task.flow_type,
            },
        )
    ]


def resources_list_for_common_flows_project(common_flow_id_list, project_id, tenant_id):
    qs = (
        CommonTemplate.objects.tenant_filter(tenant_id)
        .filter(id__in=common_flow_id_list, is_deleted=False)
        .values("id", "pipeline_template__creator", "pipeline_template__name")
    )

    return [
        [
            Resource(
                IAMMeta.SYSTEM_ID,
                IAMMeta.COMMON_FLOW_RESOURCE,
                str(value["id"]),
                {
                    "iam_resource_owner": value["pipeline_template__creator"],
                    "_bk_iam_path_": "/project,{}/".format(project_id),
                    "name": value["pipeline_template__name"],
                },
            )
        ]
        for value in qs
    ]


def resources_for_type(resource_type, resource_id, tenant_id):
    """Load a single valid resource from the current tenant.

    Callers must never construct topology from request-supplied attributes.
    """

    factories = {
        IAMMeta.PROJECT_RESOURCE: resources_for_project,
        IAMMeta.FLOW_RESOURCE: resources_for_flow,
        IAMMeta.TASK_RESOURCE: resources_for_task,
        IAMMeta.COMMON_FLOW_RESOURCE: resources_for_common_flow,
        IAMMeta.MINI_APP_RESOURCE: resources_for_mini_app,
        IAMMeta.PERIODIC_TASK_RESOURCE: resources_for_periodic_task,
        IAMMeta.CLOCKED_TASK_RESOURCE: resources_for_clocked_task,
    }
    factory = factories.get(resource_type)
    if factory is None:
        return []
    return factory(resource_id, tenant_id)
