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

from gcloud.iam_auth import IAMMeta
from gcloud.iam_auth.repository import local_resource_queryset

logger = logging.getLogger(__name__)


def _grant_creator(resource_type, resource_id, tenant_id, project_id):
    from gcloud.iam_auth.v3 import client_for

    try:
        obj = local_resource_queryset(resource_type, tenant_id).filter(pk=resource_id).first()
        if not obj or not obj.creator or getattr(obj, "project_id", None) != project_id:
            return
        data = resource_creator_action_params(obj, resource_type, project_id is not None)
        ok, _ = client_for(tenant_id).grant_resource_creator_actions(data, bk_username=obj.creator)
        if not ok:
            logger.error("IAM V3 creator grant failed for %s/%s", resource_type, resource_id)
    except Exception:
        logger.exception("IAM V3 creator grant failed for %s/%s", resource_type, resource_id)


def grant_on_commit(instance, resource_type):
    """Grant only newly created V3 resources, using their final owner after commit."""
    if settings.IAM_VERSION != "v3" or not instance.pk:
        return
    project_id = getattr(instance, "project_id", None)
    if resource_type == IAMMeta.COMMON_FLOW_RESOURCE:
        tenant_id = instance.tenant_id
    elif project_id:
        tenant_id = instance.project.tenant_id
    else:
        return
    resource_id = instance.pk
    transaction.on_commit(lambda: _grant_creator(resource_type, resource_id, tenant_id, project_id))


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
