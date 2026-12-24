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

from django.test import SimpleTestCase, override_settings

from packages.blueking.component.base import ComponentAPI
from packages.blueking.component.client import ComponentClient


@override_settings(OPEN_VER="community")
class CCSupplierAccountTest(SimpleTestCase):
    def setUp(self):
        request = patch("packages.blueking.component.client.requests.request")
        self.send = request.start()
        self.addCleanup(request.stop)
        self.send.return_value.status_code = 200
        self.send.return_value.json.return_value = {"result": True, "message": "", "data": {}}
        self.client = ComponentClient()
        self.cc = self.client.cc

    def payload(self):
        request = self.send.call_args.kwargs
        return json.loads(request["data"]) if self.send.call_args.args[0] == "POST" else request["params"]

    def test_all_community_cc_requests_omit_supplier(self):
        apis = {name: api for name, api in vars(self.cc).items() if isinstance(api, ComponentAPI)}
        self.assertIn("search_business", apis)
        self.assertIn("get_biz_internal_module", apis)
        for name, api in apis.items():
            with self.subTest(api=name):
                self.send.reset_mock()
                api(bk_biz_id=3, bk_supplier_account="legacy")
                self.send.assert_called_once()
                self.assertEqual(self.payload(), {"bk_biz_id": 3})

    def test_default_and_explicit_accounts_are_omitted_without_mutating_input(self):
        for account in [None, "", 0, "0", "legacy"]:
            for api in [self.cc.search_set, self.cc.search_module, self.cc.get_biz_internal_module]:
                with self.subTest(api=api.path, account=account):
                    params = {"bk_supplier_account": account, "bk_biz_id": 3}
                    api(params, bk_biz_id=4)
                    self.assertEqual(self.payload(), {"bk_biz_id": 4})
                    self.assertEqual(params, {"bk_supplier_account": account, "bk_biz_id": 3})

    def test_business_query_with_only_supplier_sends_empty_object(self):
        self.cc.search_business({"bk_supplier_account": 0})
        self.assertEqual(self.payload(), {})

    def test_no_retry_or_recursive_deletion_on_write_failure(self):
        self.send.return_value.json.return_value = {"result": False, "message": "error"}
        data = {"bk_supplier_account": "nested"}
        result = self.cc.update_set({"bk_supplier_account": "0", "data": data}, bk_supplier_account="legacy")
        self.assertFalse(result["result"])
        self.send.assert_called_once()
        self.assertEqual(self.payload(), {"data": {"bk_supplier_account": "nested"}})

    @override_settings(OPEN_VER="enterprise")
    def test_non_community_cc_keeps_supplier(self):
        for api in [
            self.cc.search_business,
            self.cc.search_object_attribute,
            self.cc.get_biz_internal_module,
            self.cc.create_set,
        ]:
            for account in [0, "0", "legacy"]:
                with self.subTest(api=api.path, account=account):
                    api(bk_supplier_account=account)
                    self.assertEqual(self.payload(), {"bk_supplier_account": account})

    def test_other_components_keep_supplier(self):
        self.client.jobv3.execute_job_plan(bk_supplier_account="legacy")
        self.assertEqual(self.payload(), {"bk_supplier_account": "legacy"})
