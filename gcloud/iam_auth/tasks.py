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

from celery import current_app
from django.conf import settings
from django.core.cache import cache

from gcloud.iam_auth import IAMMeta
from gcloud.iam_auth.resource_creator_action.utils import grant_creators, resource_creator_action_attribute_params


@current_app.task
def register_grant_resource_creator_task(username, tenant_id="default"):
    # Queued 7.2 messages only contain username and belong to the default tenant.
    if settings.IAM_VERSION != "v3":
        return
    from gcloud.iam_auth.v3 import client_for

    client = client_for(tenant_id)
    for kind in (IAMMeta.TASK_RESOURCE, IAMMeta.CLOCKED_TASK_RESOURCE):
        payload = resource_creator_action_attribute_params(
            kind, username, [{"id": "iam_resource_owner", "name": "资源创建者"}]
        )
        ok, _ = client.grant_resource_creator_action_attributes(payload, bk_username=username)
        if not ok:
            raise RuntimeError("IAM V3 creator attribute grant failed")
    cache.set(f"iam:v3:creator:{tenant_id}:{username}", True, 3600)


@current_app.task
def retry_creator_grant(resource_type, failed, creator, batch, tenant_id="default"):
    """Retry just once without granting on normal edits or after switching to V4."""
    if settings.IAM_VERSION == "v3" and creator:
        grant_creators(resource_type, dict(failed), batch, tenant_id, expected_creator=creator)
