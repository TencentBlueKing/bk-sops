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
from django.db.models import Value
from rest_framework import permissions

from gcloud.contrib.audit.utils import bk_audit_add_event
from gcloud.contrib.function.models import FunctionTask
from gcloud.core.apis.drf.resource_helpers import ViewSetResourceHelper
from gcloud.core.apis.drf.serilaziers.function_task import FunctionTaskSerializer
from gcloud.core.apis.drf.viewsets import GcloudListViewSet
from gcloud.iam_auth import IAMMeta, get_iam_client, res_factory
from gcloud.iam_auth.backends import backend_class
from gcloud.iam_auth.conf import TASK_ACTIONS
from gcloud.iam_auth.scope_resolver import ScopeResolver


class FunctionTaskPermission(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(request.user.tenant_id)


class FunctionTaskViewSet(GcloudListViewSet):
    queryset = FunctionTask.objects.filter(task__is_deleted=Value(0))
    serializer_class = FunctionTaskSerializer
    permission_classes = [permissions.IsAuthenticated, FunctionTaskPermission]
    filter_fields = {
        "id": ["exact"],
        "task_id": ["exact"],
        "task__project__id": ["exact"],
        "task__pipeline_instance__name": ["icontains", "contains"],
        "task__pipeline_instance__is_started": ["exact"],
        "task__pipeline_instance__is_finished": ["exact"],
        "task__pipeline_instance__is_revoked": ["exact"],
        "creator": ["exact", "icontains"],
        "claimant": ["exact", "icontains"],
        "status": ["exact"],
        "create_time": ["gte", "lte"],
        "claim_time": ["gte", "lte"],
    }
    taskflow_multi_tenant_filter = True

    @staticmethod
    def iam_resource_helper(tenant_id):
        iam_client = get_iam_client(tenant_id=tenant_id)
        return ViewSetResourceHelper(
            iam=iam_client,
            resource_func=res_factory.resources_for_function_task_obj,
            actions=TASK_ACTIONS,
            id_field="task.id",
        )

    def list(self, request, *args, **kwargs):
        bk_audit_add_event(username=request.user.username, action_id=backend_class().function_list_action)
        return super(FunctionTaskViewSet, self).list(request, *args, **kwargs)

    def get_queryset(self):
        queryset = super().get_queryset().filter(task__project__tenant_id=self.request.user.tenant_id)
        params = self.request.query_params
        scope_kwargs = {}
        if params.get("task__project__id"):
            scope_kwargs["project_id"] = params["task__project__id"]
        if params.get("id") or params.get("task_id"):
            candidates = queryset
            if params.get("id"):
                candidates = candidates.filter(id=params["id"])
            if params.get("task_id"):
                candidates = candidates.filter(task_id=params["task_id"])
            scope_kwargs["resource_ids"] = candidates.values_list("task_id", flat=True)
        resolver = ScopeResolver()
        if resolver.require_global_function_view(self.request.user.username, self.request.user.tenant_id):
            return queryset
        project_scope = resolver.authorized_scope(
            self.request.user.username,
            self.request.user.tenant_id,
            IAMMeta.FUNCTION_TASK_VIEW_ACTION,
        )
        task_scope = resolver.authorized_scope(
            self.request.user.username,
            self.request.user.tenant_id,
            IAMMeta.TASK_VIEW_ACTION,
            **scope_kwargs,
        )
        project_queryset = project_scope.queryset(IAMMeta.PROJECT_RESOURCE)
        task_queryset = task_scope.queryset(IAMMeta.TASK_RESOURCE)
        project_ids = (
            project_queryset.values("id")
            if project_queryset is not None
            else project_scope.ids(IAMMeta.PROJECT_RESOURCE)
        )
        task_ids = task_queryset.values("id") if task_queryset is not None else task_scope.ids(IAMMeta.TASK_RESOURCE)
        return queryset.filter(task__project_id__in=project_ids, task_id__in=task_ids)
