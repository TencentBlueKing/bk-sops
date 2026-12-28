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
from django.core.cache import cache
from django.dispatch import receiver

from gcloud.core.signals import user_enter
from gcloud.core.utils.sites.open.tenant_tools import get_current_tenant_id
from gcloud.iam_auth.tasks import register_grant_resource_creator_task


@receiver(user_enter)
def user_enter_handler(username, **kwargs):
    if settings.IAM_VERSION != "v3":
        return
    tenant_id = get_current_tenant_id()
    key = f"iam:v3:creator:{tenant_id}:{username}"
    # Coalesce concurrent page loads, including while IAM or the queue is unavailable.
    # Only a successful grant sets the separate one-hour cache entry.
    if not cache.get(key) and cache.add(f"{key}:pending", True, timeout=60):
        register_grant_resource_creator_task.delay(username=username, tenant_id=tenant_id)
