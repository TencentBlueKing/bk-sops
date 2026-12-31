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
import json
import logging
from collections.abc import Iterable

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import BooleanField, ExpressionWrapper, Q
from django.utils.translation import gettext_lazy as _
from django_filters import CharFilter
from drf_yasg.utils import swagger_auto_schema
from pipeline.models import TemplateRelationship, TemplateScheme
from rest_framework import permissions, status
from rest_framework.decorators import action
from rest_framework.exceptions import ErrorDetail, PermissionDenied
from rest_framework.pagination import LimitOffsetPagination
from rest_framework.response import Response
from webhook.api import verify_webhook_endpoint

from gcloud import err_code
from gcloud.contrib.audit.utils import bk_audit_add_event
from gcloud.contrib.collection.models import Collection
from gcloud.contrib.operate_record.constants import OperateSource, OperateType, RecordType
from gcloud.contrib.operate_record.signal import operate_record_signal
from gcloud.core.apis.drf.exceptions import ValidationException
from gcloud.core.apis.drf.filters import BooleanPropertyFilter
from gcloud.core.apis.drf.filtersets import PropertyFilterSet
from gcloud.core.apis.drf.permission import HAS_OBJECT_PERMISSION, IamPermission, IamPermissionInfo
from gcloud.core.apis.drf.resource_helpers import ViewSetResourceHelper
from gcloud.core.apis.drf.serilaziers.task_template import (
    AuthorizedTaskTemplateCreateSerializer,
    CreateTaskTemplateSerializer,
    ProjectFilterQuerySerializer,
    ProjectInfoQuerySerializer,
    TaskTemplateListSerializer,
    TaskTemplateSerializer,
    TemplateLabelQuerySerializer,
    TopCollectionTaskTemplateSerializer,
    WebhookConfigQuerySerializer,
    resolve_template_create_project_id,
)
from gcloud.core.apis.drf.viewsets.base import GcloudCommonMixin, GcloudModelViewSet
from gcloud.core.models import Project
from gcloud.iam_auth import IAMMeta, get_iam_client, res_factory
from gcloud.iam_auth.creator import local_creator_matches
from gcloud.iam_auth.exceptions import IAMResourceNotFound
from gcloud.label.models import Label, TemplateLabelRelation
from gcloud.taskflow3.models import TaskConfig, TaskTemplate
from gcloud.tasktmpl3.signals import post_template_save_commit
from gcloud.template_base.domains.template_manager import TemplateManager
from gcloud.user_custom_config.constants import TASKTMPL_ORDERBY_OPTIONS
from gcloud.utils.webhook import apply_webhook_configs, clear_scope_webhooks, get_webhook_configs

logger = logging.getLogger("root")
manager = TemplateManager(template_model_cls=TaskTemplate)


class TaskTemplatePermission(IamPermission):
    actions = {
        "list": IamPermissionInfo(
            IAMMeta.PROJECT_VIEW_ACTION, res_factory.resources_for_project, id_field="project__id"
        ),
        "list_with_top_collection": IamPermissionInfo(
            IAMMeta.PROJECT_VIEW_ACTION, res_factory.resources_for_project, id_field="project__id"
        ),
        "retrieve": IamPermissionInfo(
            IAMMeta.FLOW_VIEW_ACTION, res_factory.resources_for_flow_obj, HAS_OBJECT_PERMISSION
        ),
        "destroy": IamPermissionInfo(
            IAMMeta.FLOW_DELETE_ACTION, res_factory.resources_for_flow_obj, HAS_OBJECT_PERMISSION
        ),
        "update": IamPermissionInfo(
            IAMMeta.FLOW_EDIT_ACTION, res_factory.resources_for_flow_obj, HAS_OBJECT_PERMISSION
        ),
        "partial_update": IamPermissionInfo(
            IAMMeta.FLOW_EDIT_ACTION, res_factory.resources_for_flow_obj, HAS_OBJECT_PERMISSION
        ),
        "enable_independent_subprocess": IamPermissionInfo(
            IAMMeta.PROJECT_VIEW_ACTION, res_factory.resources_for_project, id_field="project_id"
        ),
        "common_info": IamPermissionInfo(
            IAMMeta.PROJECT_VIEW_ACTION, res_factory.resources_for_project, id_field="project__id"
        ),
        "update_template_labels": IamPermissionInfo(
            IAMMeta.FLOW_EDIT_ACTION, res_factory.resources_for_flow_obj, HAS_OBJECT_PERMISSION
        ),
        # 该接口为 detail=False 的 POST，会驱动服务端向外部 URL 发起验证请求(出站请求/潜在 SSRF 入口)，
        # 因此不能下放到 PROJECT_VIEW(任意项目查看者均可触发出站请求)。受限于 detail=False 无法做对象级
        # FLOW_EDIT，这里收敛为项目级的写意图权限 FLOW_CREATE(具备在该项目下编排流程的权限方可校验 webhook)。
        "verify_webhook_configuration": IamPermissionInfo(
            IAMMeta.FLOW_CREATE_ACTION, res_factory.resources_for_project, id_field="project_id"
        ),
    }

    def has_permission(self, request, view):
        if view.action != "create":
            return super().has_permission(request, view)

        project = view.get_create_project(request)
        self.iam_auth_check(
            request, action=IAMMeta.FLOW_CREATE_ACTION, resources=res_factory.resources_for_project_obj(project)
        )
        view.authorized_project = project
        return True

    def has_object_permission(self, request, view, obj):
        """Keep the V3 creator semantics without calling the removed V3 grant SDK."""
        if local_creator_matches(request.user.username, obj.pipeline_template.creator):
            return True
        return super().has_object_permission(request, view, obj)


class TaskTemplateFilter(PropertyFilterSet):
    label_ids = CharFilter(method="filter_by_label_ids")

    class Meta:
        model = TaskTemplate
        fields = {
            "id": ["exact", "in"],
            "pipeline_template__name": ["icontains"],
            "pipeline_template__creator": ["exact"],
            "pipeline_template__editor": ["exact"],
            "category": ["exact"],
            "pipeline_template__has_subprocess": ["exact"],
            "pipeline_template__edit_time": ["gte", "lte"],
            "pipeline_template__create_time": ["gte", "lte"],
            "project__id": ["exact"],
            "executor_proxy": ["exact"],
        }
        property_fields = [("subprocess_has_update", BooleanPropertyFilter, ["exact"])]

    def filter_by_label_ids(self, query, name, value):
        label_ids = [int(label_id) for label_id in value.strip().replace(",", "|").split("|") if label_id.strip()]
        template_ids = list(
            TemplateLabelRelation.objects.filter(label_id__in=label_ids).values_list("template_id", flat=True)
        )
        condition = {"id__in": template_ids}
        return query.filter(**condition)


class TaskTemplateViewSet(GcloudModelViewSet, GcloudCommonMixin):
    queryset = TaskTemplate.objects.filter(pipeline_template__isnull=False, is_deleted=False)
    pagination_class = LimitOffsetPagination
    filterset_class = TaskTemplateFilter
    permission_classes = [permissions.IsAuthenticated, TaskTemplatePermission]
    ordering_fields = ["pipeline_template"] + [order["value"] for order in TASKTMPL_ORDERBY_OPTIONS]
    project_multi_tenant_filter = True

    @staticmethod
    def iam_resource_helper(tenant_id):
        iam_client = get_iam_client(tenant_id=tenant_id)
        return ViewSetResourceHelper(
            iam=iam_client,
            resource_func=res_factory.resources_for_flow_obj,
            actions=[
                IAMMeta.FLOW_VIEW_ACTION,
                IAMMeta.FLOW_EDIT_ACTION,
                IAMMeta.FLOW_DELETE_ACTION,
                IAMMeta.FLOW_CREATE_TASK_ACTION,
                IAMMeta.FLOW_CREATE_CLOCKED_TASK_ACTION,
                IAMMeta.FLOW_CREATE_MINI_APP_ACTION,
                IAMMeta.FLOW_CREATE_PERIODIC_TASK_ACTION,
            ],
        )

    def injection_auth_actions(self, request, serializer_data, queryset_data):
        """重写权限注入方法，为创建人赋予所有权限"""
        # 获取父类的权限检查结果
        auth_result = super().injection_auth_actions(request, serializer_data, queryset_data)
        helper = self.iam_resource_helper(request.user.tenant_id)
        all_actions = helper.actions

        # 统一处理单个实例和列表情况
        instances = [queryset_data] if not isinstance(queryset_data, Iterable) else queryset_data
        data_list = [serializer_data] if not isinstance(queryset_data, Iterable) else serializer_data

        for data, instance in zip(data_list, instances):
            if hasattr(instance, "pipeline_template") and local_creator_matches(
                request.user.username, instance.pipeline_template.creator
            ):
                data["auth_actions"] = all_actions

        return auth_result

    def get_serializer_class(self):
        if self.action in ["list", "list_with_top_collection"]:
            return TaskTemplateListSerializer
        return TaskTemplateSerializer

    def _sync_template_lables(self, template_id, label_ids):
        """
        创建或更新模板时同步模板标签数据
        """
        label_ids = list(set(label_ids))
        if not Label.objects.check_label_ids(label_ids):
            message = _("流程保存失败: 流程设置的标签不存在, 请检查配置后重试 | _sync_template_lables")
            logger.error(message)
            return Response({"detail": ErrorDetail(message, err_code.REQUEST_PARAM_INVALID.code)}, exception=True)
        try:
            TemplateLabelRelation.objects.set_labels_for_template(template_id, label_ids)
        except Exception as e:
            return Response({"detail": ErrorDetail(str(e), err_code.REQUEST_PARAM_INVALID.code)}, exception=True)

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        serializer = self.get_serializer(page if page is not None else queryset, many=True)
        # 注入权限
        data = self.injection_auth_actions(request, serializer.data, serializer.instance)
        user_model = get_user_model()
        collected_templates = (
            user_model.objects.get(username=request.user.username).tasktemplate_set.all().values_list("id", flat=True)
        )
        template_ids = [obj["id"] for obj in data]
        templates_labels = TemplateLabelRelation.objects.fetch_templates_labels(template_ids)
        for obj in data:
            obj["is_add"] = 1 if obj["id"] in collected_templates else 0
            obj["template_labels"] = templates_labels.get(obj["id"], [])
        return self.get_paginated_response(data) if page is not None else Response(data)

    @swagger_auto_schema(
        method="GET", operation_summary="带收藏指定的流程列表", responses={200: TopCollectionTaskTemplateSerializer}
    )
    @action(methods=["GET"], detail=False)
    def list_with_top_collection(self, request, *args, **kwargs):
        project_id = request.query_params["project__id"]
        order_by = request.query_params.get("order_by") or "-id"
        orderings = ("-is_collected", order_by)

        # 取出用户在当前项目的收藏id
        collection_template_ids, collection_template_map = Collection.objects.get_user_project_collection_instance_info(
            project_id=project_id, username=request.user.username, category="flow"
        )

        queryset = (
            self.filter_queryset(self.get_queryset())
            .annotate(is_collected=ExpressionWrapper(Q(id__in=collection_template_ids), output_field=BooleanField()))
            .order_by(*orderings)
        )
        page = self.paginate_queryset(queryset)
        serializer = self.get_serializer(page if page is not None else queryset, many=True)
        # 注入权限
        data = self.injection_auth_actions(request, serializer.data, serializer.instance)
        template_ids = [obj["id"] for obj in data]
        templates_labels = TemplateLabelRelation.objects.fetch_templates_labels(template_ids)
        for obj in data:
            obj["template_labels"] = templates_labels.get(obj["id"], [])
            obj["is_collected"] = 1 if obj["id"] in collection_template_ids else 0
            obj["collection_id"] = collection_template_map.get(obj["id"], -1)
        return self.get_paginated_response(data) if page is not None else Response(data)

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance)
        data = self.injection_auth_actions(request, serializer.data, instance)
        labels = TemplateLabelRelation.objects.fetch_templates_labels([instance.id]).get(instance.id, [])
        data["template_labels"] = [label["label_id"] for label in labels]
        webhook_result = get_webhook_configs(scope_code=str(instance.id))
        if not webhook_result["result"]:
            return Response(
                {"detail": ErrorDetail(webhook_result["message"], err_code.UNKNOWN_ERROR.code)}, exception=True
            )
        webhook_config = webhook_result["data"]
        data["enable_webhook"] = webhook_config.pop("enable_webhook", False)
        data["webhook_configs"] = webhook_config
        bk_audit_add_event(
            username=request.user.username,
            action_id=IAMMeta.FLOW_VIEW_ACTION,
            resource_id=IAMMeta.FLOW_RESOURCE,
            instance=instance,
        )
        return Response(data)

    @staticmethod
    def create_project_not_found(project_id):
        return IAMResourceNotFound(IAMMeta.PROJECT_RESOURCE, project_id)

    @staticmethod
    def available_create_projects(request):
        tenant_id = getattr(request.user, "tenant_id", None)
        if not tenant_id:
            raise PermissionDenied
        return Project.objects.filter(tenant_id=tenant_id, is_disable=False)

    def get_create_project(self, request):
        projects = self.available_create_projects(request)
        project_id = resolve_template_create_project_id(request)
        try:
            return projects.get(pk=project_id)
        except Project.DoesNotExist as exc:
            raise self.create_project_not_found(project_id) from exc

    def create(self, request, *args, **kwargs):
        project = getattr(self, "authorized_project", None)
        if project is None:
            raise PermissionDenied
        serializer = AuthorizedTaskTemplateCreateSerializer(
            data=request.data, context={"request": request, "authorized_project": project}
        )
        serializer.is_valid(raise_exception=True)
        name = serializer.validated_data.pop("name")
        creator = request.user.username
        pipeline_tree = json.loads(serializer.validated_data.pop("pipeline_tree"))
        description = serializer.validated_data.pop("description", "")
        webhook_configs = serializer.validated_data.pop("webhook_configs", {})
        enable_webhook = serializer.validated_data.pop("enable_webhook", None)
        with transaction.atomic():
            # 复查鉴权后的项目状态，避免同一项目下的创建请求争用排他锁。
            if not self.available_create_projects(request).filter(pk=project.pk).exists():
                raise self.create_project_not_found(project.pk)
            result = manager.create_pipeline(
                name=name, creator=creator, pipeline_tree=pipeline_tree, description=description
            )

            if not result["result"]:
                message = result["message"]
                logger.error(message)
                return Response({"detail": ErrorDetail(message, err_code.REQUEST_PARAM_INVALID.code)}, exception=True)

            serializer.validated_data["pipeline_template_id"] = result["data"].template_id
            template_labels = serializer.validated_data.pop("template_labels", [])
            self.perform_create(serializer)
            if serializer.instance.project_id != project.pk:
                raise PermissionDenied
            if enable_webhook is True and webhook_configs:
                apply_result = apply_webhook_configs(webhook_configs, str(serializer.instance.id))
                if not apply_result["result"]:
                    message = apply_result["message"]
                    logger.error(message)
                    raise ValidationException(message)
            self._sync_template_lables(serializer.instance.id, template_labels)
            headers = self.get_success_headers(serializer.data)
        # 发送信号
        post_template_save_commit.send(
            sender=TaskTemplate,
            project_id=serializer.instance.project_id,
            template_id=serializer.instance.id,
            is_deleted=False,
        )
        # 注入权限
        data = self.injection_auth_actions(request, serializer.data, serializer.instance)
        # 记录操作流水
        operate_record_signal.send(
            sender=RecordType.template,
            operator=creator,
            operate_type=OperateType.create.name,
            operate_source=OperateSource.project.name,
            instance_id=serializer.instance.id,
            project_id=serializer.instance.project.id,
        )
        bk_audit_add_event(
            username=request.user.username,
            action_id=IAMMeta.FLOW_CREATE_ACTION,
            resource_id=IAMMeta.FLOW_RESOURCE,
            instance=serializer.instance,
        )
        return Response(data, status=status.HTTP_201_CREATED, headers=headers)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        template = self.get_object()
        serializer = CreateTaskTemplateSerializer(
            template, data=request.data, partial=partial, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        # update pipeline_template
        name = serializer.validated_data.pop("name")
        editor = request.user.username
        pipeline_tree = json.loads(serializer.validated_data.pop("pipeline_tree"))
        description = serializer.validated_data.pop("description", "")
        webhook_configs = serializer.validated_data.pop("webhook_configs", {})
        enable_webhook = serializer.validated_data.pop("enable_webhook", None)
        with transaction.atomic():
            result = manager.update_pipeline(
                pipeline_template=template.pipeline_template,
                editor=editor,
                name=name,
                pipeline_tree=pipeline_tree,
                description=description,
            )

            if not result["result"]:
                message = result["message"]
                logger.error(message)
                return Response({"detail": ErrorDetail(message, err_code.REQUEST_PARAM_INVALID.code)}, exception=True)

            serializer.validated_data["pipeline_template"] = template.pipeline_template
            template_labels = serializer.validated_data.pop("template_labels")

            if enable_webhook is False:
                clear_result = clear_scope_webhooks([str(serializer.instance.id)])
                if not clear_result["result"]:
                    message = clear_result["message"]
                    logger.error(message)
                    raise ValidationException(message)

            if enable_webhook is True and webhook_configs:
                apply_result = apply_webhook_configs(webhook_configs, str(serializer.instance.id))
                if not apply_result["result"]:
                    message = apply_result["message"]
                    logger.error(message)
                    raise ValidationException(message)

            self.perform_update(serializer)
            self._sync_template_lables(serializer.instance.id, template_labels)
        # 发送信号
        post_template_save_commit.send(
            sender=TaskTemplate,
            project_id=serializer.instance.project_id,
            template_id=serializer.instance.id,
            is_deleted=serializer.instance.is_deleted,
        )
        # 注入权限
        data = self.injection_auth_actions(request, serializer.data, template)
        # 记录操作流水
        operate_record_signal.send(
            sender=RecordType.template,
            operator=editor,
            operate_type=OperateType.update.name,
            operate_source=OperateSource.project.name,
            instance_id=serializer.instance.id,
            project_id=serializer.instance.project.id,
        )
        bk_audit_add_event(
            username=request.user.username,
            action_id=IAMMeta.FLOW_EDIT_ACTION,
            resource_id=IAMMeta.FLOW_RESOURCE,
            instance=template,
        )
        return Response(data)

    def destroy(self, request, *args, **kwargs):
        template = self.get_object()
        manager = TemplateManager(TaskTemplate)
        can_delete, message = manager.can_delete(template)
        if not can_delete:
            return Response({"detail": ErrorDetail(message, err_code.REQUEST_PARAM_INVALID.code)}, exception=True)
        # 删除流程模板引用的子流程节点的执行方案
        pipeline_template_id = template.pipeline_template.template_id
        relation_queryset = TemplateRelationship.objects.filter(ancestor_template_id=pipeline_template_id)
        for relation in relation_queryset:
            relation.templatescheme_set.clear()
        clear_result = clear_scope_webhooks([template.id])
        if not clear_result["result"]:
            message = clear_result["message"]
            logger.error(message)
            return Response({"detail": ErrorDetail(message, err_code.REQUEST_PARAM_INVALID.code)}, exception=True)
        # 删除流程模板
        template.is_deleted = True
        template.save()
        # 发送信号
        post_template_save_commit.send(
            sender=TaskTemplate, project_id=template.project_id, template_id=template.id, is_deleted=template.is_deleted
        )
        # 记录操作流水
        operate_record_signal.send(
            sender=RecordType.template,
            operator=request.user.username,
            operate_type=OperateType.delete.name,
            operate_source=OperateSource.project.name,
            instance_id=template.id,
            project_id=template.project.id,
        )
        bk_audit_add_event(
            username=request.user.username,
            action_id=IAMMeta.FLOW_DELETE_ACTION,
            resource_id=IAMMeta.FLOW_RESOURCE,
            instance=template,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @swagger_auto_schema(method="GET", operation_summary="查询流程是否开启独立子流程", query_serializer=ProjectInfoQuerySerializer)
    @action(methods=["GET"], detail=True)
    def enable_independent_subprocess(self, request, *args, **kwargs):
        template_id = kwargs.get("pk")
        project_id = request.query_params.get("project_id")
        # 鉴权仅校验了请求参数 project_id 的 project_view，需进一步确认 template 确属该项目，
        # 避免借自有项目权限跨项目读取其它项目模板的子流程配置(IDOR)；
        # template_id=-1 为新建未保存场景，无归属可校验，直接放行
        if template_id and str(template_id) != "-1":
            if not TaskTemplate.objects.filter(id=template_id, project_id=project_id).exists():
                raise PermissionDenied("template does not belong to the specified project")
        independent_subprocess_enable = TaskConfig.objects.enable_independent_subprocess(project_id, template_id)
        return Response({"enable": independent_subprocess_enable})

    @swagger_auto_schema(method="GET", operation_summary="获取流程详情公开信息", query_serializer=ProjectFilterQuerySerializer)
    @action(methods=["GET"], detail=True)
    def common_info(self, request, *args, **kwargs):
        template = self.get_object()
        # 鉴权基于请求参数 project__id 的 project_view，但 get_object 按 pk 取任意模板，
        # 需确认 template 确属该项目，避免借自有项目权限跨项目读取流程名称/执行方案(IDOR)
        project_id = request.query_params.get("project__id")
        if str(template.project_id) != str(project_id):
            raise PermissionDenied("template does not belong to the specified project")
        schemes = TemplateScheme.objects.filter(template=template.pipeline_template).values_list("id", "name")
        schemes_info = [{"id": scheme_id, "name": scheme_name} for scheme_id, scheme_name in schemes]
        return Response({"name": template.name, "schemes": schemes_info})

    @swagger_auto_schema(method="POST", operation_summary="修改流程模板标签", request_body=TemplateLabelQuerySerializer)
    @action(methods=["POST"], detail=True)
    def update_template_labels(self, request, *args, **kwargs):
        label_ids = request.data.get("label_ids")
        template = self.get_object()
        try:
            self._sync_template_lables(template.id, label_ids)
        except Exception as e:
            message = str(e)
            return Response({"detail": ErrorDetail(message, err_code.REQUEST_PARAM_INVALID.code)}, exception=True)

        return Response({"name": template.name, "label_ids": label_ids})

    @swagger_auto_schema(method="POST", operation_summary="验证Webhook配置", request_body=WebhookConfigQuerySerializer)
    @action(methods=["POST"], detail=False)
    def verify_webhook_configuration(self, request, *args, **kwargs):
        serializer = WebhookConfigQuerySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        verify_data = serializer.validated_data.copy()
        verify_data.pop("project_id", None)
        verify_data["url"] = verify_data.pop("endpoint")
        try:
            verify_result = verify_webhook_endpoint(verify_data)
        except Exception:
            logger.exception("[verify_webhook_configuration] request failed")
            return Response(
                {"detail": ErrorDetail("webhook request failed", err_code.REQUEST_PARAM_INVALID.code)},
                exception=True,
            )

        if verify_result.exe_data:
            message = "HTTP请求处理失败：请求URL错误"
            return Response({"detail": ErrorDetail(message, err_code.REQUEST_PARAM_INVALID.code)}, exception=True)

        if verify_result.ok:
            return Response(status=status.HTTP_200_OK)
        else:
            logger.warning(
                "[verify_webhook_configuration] remote status=%s",
                getattr(verify_result, "response_status_code", None),
            )
            return Response(
                {"detail": ErrorDetail("webhook request failed", err_code.REQUEST_PARAM_INVALID.code)},
                exception=True,
            )
