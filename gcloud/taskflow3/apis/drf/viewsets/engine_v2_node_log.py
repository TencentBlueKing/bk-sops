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
from django.conf import settings
from drf_yasg.utils import swagger_auto_schema
from rest_framework import permissions, serializers, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from gcloud.iam_auth import IAMMeta, get_iam_client, res_factory
from gcloud.iam_auth.models import Action, Subject
from gcloud.iam_auth.shortcuts import allow_or_raise_auth_failed
from gcloud.taskflow3.domains.node_log import NodeLogDataSourceFactory, validate_node_log_params
from gcloud.taskflow3.models import TaskFlowInstance
from gcloud.utils.handlers import handle_plain_log


class EngineV2NodeLogViewPermission(permissions.BasePermission):
    def has_permission(self, request, view):
        task_id = view.kwargs["task_id"]
        tenant_id = request.user.tenant_id
        task_resources = res_factory.resources_for_task(task_id, tenant_id)
        iam = get_iam_client(tenant_id)
        allow_or_raise_auth_failed(
            iam=iam,
            system=IAMMeta.SYSTEM_ID,
            subject=Subject("user", request.user.username),
            action=Action(IAMMeta.TASK_VIEW_ACTION),
            resources=task_resources,
        )

        return True


class EngineV2NodeLogViewResponse(serializers.Serializer):
    data = serializers.CharField(read_only=True, help_text="日志内容")
    message = serializers.CharField(read_only=True, help_text="接口错误信息")
    result = serializers.BooleanField(read_only=True, help_text="请求是否成功")


class EngineV2NodeLogView(APIView):
    permission_classes = [permissions.IsAuthenticated, EngineV2NodeLogViewPermission]
    DEFAULT_PAGE = 1
    DEFAULT_PAGE_SIZE = 30

    @swagger_auto_schema(
        method="GET",
        operation_summary="获取某个节点的执行日志",
        responses={200: EngineV2NodeLogViewResponse},
    )
    @action(methods=["GET"], detail=True)
    def get(self, request, project_id, task_id, node_id, version):
        try:
            validate_node_log_params(node_id, version)
        except ValueError as e:
            return Response({"result": False, "message": str(e), "data": None}, status=status.HTTP_400_BAD_REQUEST)

        task = TaskFlowInstance.objects.filter(
            id=task_id,
            project_id=project_id,
            project__tenant_id=request.user.tenant_id,
            is_deleted=False,
        ).first()
        if not task or not task.has_node(node_id):
            return Response(
                {"result": False, "message": f"task[{task_id}] does not have node[{node_id}]", "data": None},
                status=status.HTTP_404_NOT_FOUND,
            )

        page = request.query_params.get("page", self.DEFAULT_PAGE)
        page_size = request.query_params.get("page_size", self.DEFAULT_PAGE_SIZE)
        data_source = NodeLogDataSourceFactory(settings.NODE_LOG_DATA_SOURCE).data_source
        result = data_source.fetch_node_logs(node_id, version, page=page, page_size=page_size)
        if not result["result"]:
            return Response({"result": False, "message": result["message"], "data": None})
        logs, page_info = result["data"]["logs"], result["data"]["page_info"]

        return Response(
            {
                "result": True,
                "message": "success",
                "data": handle_plain_log(logs),
                "page": page_info if page_info else {},
            }
        )
