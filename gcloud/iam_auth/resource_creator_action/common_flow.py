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
from django.db.models.signals import post_save
from django.dispatch import receiver

from gcloud.common_template.models import CommonTemplate
from gcloud.iam_auth import IAMMeta
from gcloud.iam_auth.resource_creator_action.signals import batch_create
from gcloud.iam_auth.resource_creator_action.utils import grant_on_commit, grant_templates_on_commit


@receiver(post_save, sender=CommonTemplate)
def common_flow_resource_creator_action_handler(sender, instance, created, **kwargs):
    if created and not kwargs.get("raw"):
        grant_on_commit(instance, IAMMeta.COMMON_FLOW_RESOURCE)


@receiver(batch_create, sender=CommonTemplate)
def common_flow_batch_resource_creator_action_handler(sender, instance, creator, **kwargs):
    grant_templates_on_commit(instance, IAMMeta.COMMON_FLOW_RESOURCE)
