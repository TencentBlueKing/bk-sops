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

from gcloud.constants import NON_COMMON_TEMPLATE_TYPES, PROJECT
from gcloud.iam_auth import IAMMeta, PermissionCheck, PermissionService
from gcloud.iam_auth.intercept import ViewInterceptor
from gcloud.iam_auth.request_resources import load_resource_for_request
from gcloud.iam_auth.view_interceptors.apigw.project_view import ProjectViewInterceptor


class GetTemplateInfoInterceptor(ViewInterceptor):
    def process(self, request, *args, **kwargs):
        tenant_id = request.user.tenant_id
        template_source = request.GET.get("template_source", PROJECT)
        template_id = kwargs["template_id"]

        if template_source in NON_COMMON_TEMPLATE_TYPES:
            action_id = IAMMeta.FLOW_VIEW_ACTION
            resource = load_resource_for_request(request, IAMMeta.FLOW_RESOURCE, template_id)
        else:
            ProjectViewInterceptor().process(request, *args, **kwargs)
            action_id = IAMMeta.COMMON_FLOW_VIEW_ACTION
            resource = load_resource_for_request(request, IAMMeta.COMMON_FLOW_RESOURCE, template_id)
        if request.is_trust:
            return
        PermissionService().require(request.user.username, tenant_id, PermissionCheck(action_id, resource))
