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
from collections import defaultdict
from functools import partial

from django.conf import settings
from django.db import transaction

from gcloud.constants import SYSTEM_TENANT_ID, TENANT_MODE_GLOBAL
from gcloud.iam_auth import IAMMeta
from gcloud.iam_auth.repository import local_resource_queryset

logger = logging.getLogger(__name__)


def grant_on_commit(instance, resource_type):
    """Grant only newly created V3 resources, using their final owner after commit."""
    if settings.IAM_VERSION != "v3" or not instance.pk:
        return
    _schedule_grants([instance], resource_type, batch=False)


def grant_templates_on_commit(templates, resource_type):
    """Keep V3 bulk imports batched, using the owner and name persisted at commit time."""
    if settings.IAM_VERSION == "v3":
        _schedule_grants(templates, resource_type, batch=True)


def _schedule_grants(instances, resource_type, batch):
    from gcloud.iam_auth.v3 import valid_tenant

    by_tenant = defaultdict(dict)
    project_tenants = {}
    for obj in instances:
        if not obj.pk:
            continue
        project_id = getattr(obj, "project_id", None)
        if resource_type == IAMMeta.COMMON_FLOW_RESOURCE:
            tenant_id = SYSTEM_TENANT_ID if obj.tenant_mode == TENANT_MODE_GLOBAL else obj.tenant_id
        elif project_id:
            if project_id not in project_tenants:
                project_tenants[project_id] = obj.project.tenant_id
            tenant_id = project_tenants[project_id]
        else:
            continue
        if valid_tenant(tenant_id):
            by_tenant[tenant_id][obj.pk] = project_id
    for tenant_id, projects in by_tenant.items():
        transaction.on_commit(partial(grant_creators, resource_type, projects, batch, tenant_id))


def grant_creators(resource_type, projects, batch, tenant_id, expected_creator=None):
    """Re-read the committed rows. A retry may only target the original failed creator."""
    if settings.IAM_VERSION != "v3":
        return
    try:
        if resource_type == IAMMeta.COMMON_FLOW_RESOURCE:
            from gcloud.common_template.models import CommonTemplate

            resources = CommonTemplate.objects.writable_by(tenant_id)
        else:
            resources = local_resource_queryset(resource_type, tenant_id)
        resources = resources.filter(pk__in=projects)
        if batch:
            resources = resources.select_related("pipeline_template")
        groups = defaultdict(list)
        for obj in resources:
            if not obj.creator or getattr(obj, "project_id", None) != projects[obj.pk]:
                continue
            if expected_creator is not None and obj.creator != expected_creator:
                continue
            groups[obj.creator].append(_creator_instance(obj, projects[obj.pk] is not None))
    except Exception:
        logger.exception("IAM V3 failed to load %s resources for creator grant", resource_type)
        return

    for creator, instances in groups.items():
        if _send_grant(resource_type, creator, instances, batch, tenant_id) or expected_creator is not None:
            continue
        # Never enqueue SDK payloads: the ESB client adds credentials in place.
        from gcloud.iam_auth.tasks import retry_creator_grant

        failed = [(item["id"], projects[item["id"]]) for item in instances]
        try:
            retry_creator_grant.apply_async(
                args=(resource_type, failed, creator, batch, tenant_id), countdown=30, expires=120
            )
        except Exception:
            logger.exception("IAM V3 failed to schedule %s creator grant retry", resource_type)


def _send_grant(resource_type, creator, instances, batch, tenant_id):
    from gcloud.iam_auth.v3 import client_for

    payload = {"system": IAMMeta.SYSTEM_ID, "type": resource_type, "creator": creator}
    try:
        client = client_for(tenant_id)
        if batch:
            payload["instances"] = instances
            ok, _ = client.grant_batch_resource_creator_actions(payload, bk_username=creator)
        else:
            payload.update(instances[0])
            ok, _ = client.grant_resource_creator_actions(payload, bk_username=creator)
        if not ok:
            logger.error("IAM V3 creator grant failed for %s (%s resources)", resource_type, len(instances))
        return ok
    except Exception:
        logger.exception("IAM V3 creator grant failed for %s (%s resources)", resource_type, len(instances))
        return False


def _creator_instance(instance, with_ancestors):
    params = {"id": instance.id, "name": instance.name}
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
