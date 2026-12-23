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

from types import SimpleNamespace

from django.http import JsonResponse
from django.test import RequestFactory, SimpleTestCase

from gcloud.apigw.decorators import compact_apigw_response
from gcloud.conf import settings


class CompactResponseTest(SimpleTestCase):
    def test_compact_header_does_not_change_request_origin(self):
        @compact_apigw_response(exclude_fields=["data.pipeline_tree"])
        def view(request):
            return {"result": True, "data": {"pipeline_tree": {}, "mcp": request.is_mcp_request}}

        for app_code, headers, mcp, compact in [
            ("personal", {}, False, False),
            ("personal", {"HTTP_X_BK_SOPS_COMPACT": "invalid"}, False, False),
            ("personal", {"HTTP_X_BK_SOPS_COMPACT": "true"}, False, True),
            ("v_mcp_test", {"HTTP_X_BK_SOPS_COMPACT": "false"}, True, True),
            ("test", {"HTTP_X_BKAPI_MCP_SERVER_ID": "42"}, True, True),
        ]:
            with self.subTest(app=app_code, headers=headers):
                request = RequestFactory().get("/", **headers)
                request.app = SimpleNamespace(**{settings.APIGW_MANAGER_APP_CODE_KEY: app_code})
                data = view(request)["data"]
                self.assertEqual(data["mcp"], mcp)
                self.assertEqual("pipeline_tree" not in data, compact)

    def test_error_keeps_status_headers_and_body(self):
        @compact_apigw_response(exclude_fields=["data.pipeline_tree"])
        def view(request):
            response = JsonResponse({"result": False, "message": "denied", "data": None}, status=403)
            response["X-Request-Id"] = "test"
            return response

        response = view(RequestFactory().get("/", HTTP_X_BK_SOPS_COMPACT="true"))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response["X-Request-Id"], "test")
        self.assertJSONEqual(response.content, {"result": False, "message": "denied", "data": None})
