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

from rest_framework import mixins, permissions
from rest_framework.decorators import action
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.response import Response

from gcloud.contrib.appmaker.models import AppMaker
from gcloud.contrib.audit.utils import bk_audit_add_event, bk_audit_add_event_on_commit, get_audit_snapshot
from gcloud.core.apis.drf.permission import HAS_OBJECT_PERMISSION, IamPermission, IamPermissionInfo
from gcloud.core.apis.drf.resource_helpers import ViewSetResourceHelper
from gcloud.core.apis.drf.serilaziers.appmaker import AppmakerSerializer
from gcloud.core.apis.drf.viewsets.base import GcloudReadOnlyViewSet
from gcloud.iam_auth import IAMMeta, get_iam_client, res_factory
from gcloud.iam_auth.backends import backend_class
from gcloud.iam_auth.scope_resolver import ScopeResolver
from gcloud.tasktmpl3.models import TaskTemplate


class AppmakerPermission(IamPermission):
    actions = {
        "list": IamPermissionInfo(
            IAMMeta.PROJECT_VIEW_ACTION, res_factory.resources_for_project, id_field="project__id"
        ),
        "capabilities": IamPermissionInfo(
            IAMMeta.PROJECT_VIEW_ACTION, res_factory.resources_for_project, id_field="project__id"
        ),
        "retrieve": IamPermissionInfo(
            IAMMeta.MINI_APP_VIEW_ACTION, res_factory.resources_for_mini_app_obj, check_hook=HAS_OBJECT_PERMISSION
        ),
        "destroy": IamPermissionInfo(
            IAMMeta.MINI_APP_DELETE_ACTION, res_factory.resources_for_mini_app_obj, HAS_OBJECT_PERMISSION
        ),
    }


class AppmakerListViewSet(GcloudReadOnlyViewSet, mixins.DestroyModelMixin):
    project_id_multi_tenant_filter = True
    queryset = AppMaker.objects.filter(is_deleted=False)
    serializer_class = AppmakerSerializer
    permission_classes = [permissions.IsAuthenticated, AppmakerPermission]
    filter_fields = {"editor": ["exact"], "project__id": ["exact"], "edit_time": ["gte", "lte"], "name": ["icontains"]}
    pagination_class = LimitOffsetPagination

    def get_queryset(self):
        queryset = super().get_queryset()
        if getattr(self, "action", None) != "list":
            return queryset
        if backend_class().project_level_app_list:
            # The list action already requires project_view. Details still require mini_app_view.
            return queryset.filter(
                project_id=self.request.query_params["project__id"], project__tenant_id=self.request.user.tenant_id
            )
        mini_app_scope = ScopeResolver().authorized_scope(
            self.request.user.username,
            self.request.user.tenant_id,
            IAMMeta.MINI_APP_VIEW_ACTION,
            project_id=self.request.query_params.get("project__id"),
        )
        authorized_queryset = mini_app_scope.queryset(IAMMeta.MINI_APP_RESOURCE)
        if authorized_queryset is None:
            return queryset.filter(id__in=mini_app_scope.ids(IAMMeta.MINI_APP_RESOURCE))
        return queryset.filter(id__in=authorized_queryset.values("id"))

    @action(methods=["GET"], detail=False, url_path="capabilities")
    def capabilities(self, request, *args, **kwargs):
        project_id = request.query_params["project__id"]
        resolver = ScopeResolver()
        can_view = backend_class().project_level_app_list
        if not can_view:
            mini_app_scope = resolver.authorized_scope(
                request.user.username,
                request.user.tenant_id,
                IAMMeta.MINI_APP_VIEW_ACTION,
                project_id=project_id,
            )
            can_view = mini_app_scope.contains(IAMMeta.PROJECT_RESOURCE, project_id) or self._scope_has_resource(
                mini_app_scope,
                IAMMeta.MINI_APP_RESOURCE,
                AppMaker.objects.filter(
                    project_id=project_id,
                    project__tenant_id=request.user.tenant_id,
                    is_deleted=False,
                ),
            )
        flow_scope = resolver.authorized_scope(
            request.user.username,
            request.user.tenant_id,
            IAMMeta.FLOW_CREATE_MINI_APP_ACTION,
            project_id=project_id,
        )
        project_id = str(project_id)
        can_create = flow_scope.contains(IAMMeta.PROJECT_RESOURCE, project_id) or self._scope_has_resource(
            flow_scope,
            IAMMeta.FLOW_RESOURCE,
            TaskTemplate.objects.filter(
                project_id=project_id,
                project__tenant_id=request.user.tenant_id,
                is_deleted=False,
            ),
        )
        return Response({"can_view": can_view, "can_create": can_create})

    @staticmethod
    def _scope_has_resource(scope, resource_type, queryset):
        authorized_queryset = scope.queryset(resource_type)
        ids = authorized_queryset.values("id") if authorized_queryset is not None else scope.ids(resource_type)
        return queryset.filter(id__in=ids).exists()

    @staticmethod
    def iam_resource_helper(tenant_id):
        iam_client = get_iam_client(tenant_id=tenant_id)
        return ViewSetResourceHelper(
            iam=iam_client,
            resource_func=res_factory.resources_for_mini_app_obj,
            actions=[
                IAMMeta.MINI_APP_CREATE_TASK_ACTION,
                IAMMeta.MINI_APP_DELETE_ACTION,
                IAMMeta.MINI_APP_EDIT_ACTION,
                IAMMeta.MINI_APP_VIEW_ACTION,
            ],
        )

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        bk_audit_add_event(
            username=request.user.username,
            action_id=IAMMeta.MINI_APP_VIEW_ACTION,
            resource_id=IAMMeta.MINI_APP_RESOURCE,
            instance=instance,
        )
        return super(AppmakerListViewSet, self).retrieve(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        origin_data = get_audit_snapshot(IAMMeta.MINI_APP_RESOURCE, instance)
        response = super(AppmakerListViewSet, self).destroy(request, *args, **kwargs)
        bk_audit_add_event_on_commit(
            username=request.user.username,
            action_id=IAMMeta.MINI_APP_DELETE_ACTION,
            resource_id=IAMMeta.MINI_APP_RESOURCE,
            instance=instance,
            origin_data=origin_data,
            data={"id": instance.id, "is_deleted": True},
        )
        return response
