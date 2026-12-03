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
from django.utils.translation import gettext_lazy as _
from rest_framework import permissions

from gcloud.core.apis.drf.filtersets import ALL_LOOKUP, AllLookupSupportFilterSet
from gcloud.core.apis.drf.serilaziers import BusinessSerializer
from gcloud.core.apis.drf.viewsets.base import GcloudReadOnlyViewSet
from gcloud.core.models import Business


class BusinessFilter(AllLookupSupportFilterSet):
    class Meta:
        model = Business
        fields = [
            "cc_id",
            "cc_name",
            "cc_owner",
            "cc_company",
        ]

        lookups = ALL_LOOKUP


class BusinessSetViewSet(GcloudReadOnlyViewSet):
    queryset = Business.objects.exclude(status="disabled").exclude(
        life_cycle__in=[Business.LIFE_CYCLE_CLOSE_DOWN, _("停运")]
    )
    serializer_class = BusinessSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_class = BusinessFilter

    @property
    def model_multi_tenant_filter(self):
        return settings.ENABLE_MULTI_TENANT_MODE
