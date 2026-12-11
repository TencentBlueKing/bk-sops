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

from gcloud.core.apis.drf.viewsets.base import GcloudListViewSet
from gcloud.periodictask.models import PeriodicTaskHistory
from gcloud.contrib.admin.serializers.admin_periodic_task_history import AdminPeriodicTaskHistorySerializer
from gcloud.contrib.admin.permission import IsAdminPermission


class PeriodicTaskHistoryViewSet(GcloudListViewSet):
    queryset = PeriodicTaskHistory.objects.all().order_by("-id")
    serializer_class = AdminPeriodicTaskHistorySerializer
    permission_classes = [IsAdminPermission]
    filter_fields = ["task__id"]

    def get_queryset(self):
        queryset = super().get_queryset()
        user = getattr(self.request, "user", None)
        if user is None or getattr(user, "is_superuser", False):
            return queryset
        # 非超管只能查看本租户任务的历史记录
        return queryset.filter(task__project__tenant_id=getattr(user, "tenant_id", ""))
