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
from django.contrib.auth.signals import user_logged_in
from django.db.models.signals import post_save
from django.dispatch import receiver

from gcloud.core.models import Business
from gcloud.core.utils.sites.open.tenant_tools import set_current_tenant_id


@receiver(user_logged_in)
def sync_login_tenant(sender, user, **kwargs):
    # 首次登录时 TenantMiddleware 已处理过匿名用户，登录后需同步真实用户的租户。
    tenant_id = getattr(user, "tenant_id", "")
    if not tenant_id and not settings.ENABLE_MULTI_TENANT_MODE:
        tenant_id = user.tenant_id = "default"
    set_current_tenant_id(tenant_id or "")


@receiver(post_save, sender=Business)
def business_post_save_handler(sender, instance, created, **kwargs):
    if created:
        pass
