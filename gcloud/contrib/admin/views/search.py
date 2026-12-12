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

import ujson as json
from django.http.response import JsonResponse
from django.views.decorators.http import require_POST

from gcloud.core.models import Project
from gcloud.iam_auth.intercept import iam_intercept
from gcloud.iam_auth.view_interceptors.admin import AdminViewViewInterceptor
from gcloud.taskflow3.models import TaskFlowInstance
from gcloud.tasktmpl3.models import TaskTemplate


class AdminSearchMatcher(object):
    def __init__(self, keyword, tenant_id=None):
        self.keyword = keyword
        self.tenant_id = tenant_id
        self.id_keyword = None
        try:
            self.id_keyword = int(keyword)
        except Exception:
            pass

    def match(self):
        matched = []

        if self.id_keyword:
            matched.extend(self._match_id())
        else:
            matched.extend(self._match_str())

        return {"matched": matched}

    def _match_id(self):
        matched = []

        template_qs = TaskTemplate.objects.filter(id=self.id_keyword)
        task_qs = TaskFlowInstance.objects.filter(id=self.id_keyword)
        if self.tenant_id is not None:
            if not self.tenant_id:
                return matched
            template_qs = template_qs.filter(project__tenant_id=self.tenant_id)
            task_qs = task_qs.filter(project__tenant_id=self.tenant_id)

        if template_qs.exists():
            matched.append({"type": "flow", "filter": {"id": self.id_keyword}})

        if task_qs.exists():
            matched.append({"type": "task", "filter": {"id": self.id_keyword}})

        return matched

    def _match_str(self):
        matched = []

        qs = Project.objects.filter(name=self.keyword)
        if self.tenant_id is not None:
            if not self.tenant_id:
                return matched
            qs = qs.filter(tenant_id=self.tenant_id)
        if qs.exists():
            first_match_project = qs[0]
            matched.extend(
                [
                    {"type": "flow", "filter": {"project__id": first_match_project.id}},
                    {"type": "task", "filter": {"project__id": first_match_project.id}},
                ]
            )

        return matched


@require_POST
@iam_intercept(AdminViewViewInterceptor())
def search(request):
    data = json.loads(request.body)
    keyword = data.get("keyword", "")
    tenant_id = None if getattr(request.user, "is_superuser", False) else getattr(request.user, "tenant_id", "")

    match_result = AdminSearchMatcher(keyword=keyword, tenant_id=tenant_id).match()

    return JsonResponse({"result": True, "data": match_result})
