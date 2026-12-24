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

import json
from unittest.mock import patch

from django.test import override_settings

from gcloud.core.models import Business, EnvironmentVariables

from .utils import APITest


class RegisterProjectTest(APITest):
    def url(self):
        return "/apigw/register_project/"

    @patch("gcloud.apigw.views.register_project.bk_audit_add_event_on_commit")
    @override_settings(OPEN_VER="community")
    @patch("packages.blueking.component.client.requests.request")
    def test_register_project_with_old_and_new_cc(self, send, audit):
        EnvironmentVariables.objects.create(key="BKAPP_DEFAULT_SUPPLIER_ACCOUNT", value="default-owner")
        send.return_value.status_code = 200
        cases = [
            ({}, "default-owner"),
            ({"bk_supplier_account": "legacy"}, "legacy"),
            ({"bk_supplier_account": 0}, "0"),
            ({"bk_supplier_account": ""}, "default-owner"),
        ]
        for extra, expected in cases:
            with self.subTest(extra=extra):
                biz = {"bk_biz_name": "test", "time_zone": "Asia/Shanghai", **extra}
                send.return_value.json.return_value = {"result": True, "message": "", "data": {"info": [biz]}}
                response = self.client.post(self.url(), {"bk_biz_id": 3}, content_type="application/json")
                self.assertTrue(response.json()["result"], response.content)
                self.assertEqual(Business.objects.get(cc_id=3).cc_owner, expected)
                self.assertIn("/cc/search_business/", send.call_args.args[1])
                self.assertEqual(json.loads(send.call_args.kwargs["data"]), {"condition": {"bk_biz_id": 3}})
        self.assertEqual(send.call_count, len(cases))
        self.assertEqual(audit.call_count, len(cases))
