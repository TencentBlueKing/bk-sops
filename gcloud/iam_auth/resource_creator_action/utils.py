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

from django.conf import settings
from django.db import transaction

from bksops_iam_migrations.models import PendingCreatorGrant
from gcloud.iam_auth import IAMMeta
from gcloud.iam_auth.repository import local_resource_queryset

logger = logging.getLogger(__name__)


def deliver(grant):
    from gcloud.iam_auth.v3 import client_for

    resource = local_resource_queryset(grant.resource_type, grant.tenant_id).filter(pk=grant.resource_id).first()
    # Do not re-grant deleted, moved or transferred resources.
    if resource and resource.creator == grant.creator and getattr(resource, "project_id", None) == grant.project_id:
        payload = resource_creator_action_params(resource, grant.resource_type, grant.project_id is not None)
        ok, _ = client_for(grant.tenant_id).grant_resource_creator_actions(payload)
        if not ok:
            raise RuntimeError("IAM V3 creator grant failed")
    grant.delete()


def deliver_after_commit(grant):
    try:
        deliver(grant)
    except Exception:
        logger.exception("IAM V3 creator grant %s pending retry", grant.pk)


def record_creation(instance, resource_type):
    if settings.ENABLE_MULTI_TENANT_MODE or not settings.IAM_SWITCH_ENABLED:
        return
    if resource_type in (IAMMeta.FLOW_RESOURCE, IAMMeta.COMMON_FLOW_RESOURCE) and not instance.pipeline_template_id:
        return
    if resource_type != IAMMeta.COMMON_FLOW_RESOURCE and not instance.project_id:
        return
    if not instance.pk or not instance.creator:
        return
    tenant_id = instance.tenant_id if resource_type == IAMMeta.COMMON_FLOW_RESOURCE else instance.project.tenant_id
    grant, created = PendingCreatorGrant.objects.get_or_create(
        tenant_id=tenant_id,
        resource_type=resource_type,
        resource_id=instance.pk,
        defaults={"creator": instance.creator, "project_id": getattr(instance, "project_id", None)},
    )
    if created and settings.IAM_VERSION == "v3":
        transaction.on_commit(lambda: deliver_after_commit(grant))


def resource_creator_action_params(instance, resource_type, with_ancestors=False):
    params = {
        "system": IAMMeta.SYSTEM_ID,
        "type": resource_type,
        "id": instance.id,
        "name": instance.name,
        "creator": instance.creator,
    }
    if with_ancestors:
        params.update(
            {"ancestors": [{"system": IAMMeta.SYSTEM_ID, "type": IAMMeta.PROJECT_RESOURCE, "id": instance.project_id}]}
        )
    return params


def resource_creator_action_attribute_params(resource_type, creator, attributes):
    params = {
        "system": IAMMeta.SYSTEM_ID,
        "type": resource_type,
        "creator": creator,
        "attributes": [
            {"id": attribute["id"], "name": attribute["name"], "values": [{"id": creator, "name": creator}]}
            for attribute in attributes
        ],
    }
    return params
