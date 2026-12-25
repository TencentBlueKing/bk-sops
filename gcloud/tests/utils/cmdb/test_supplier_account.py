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

    def test_all_cc_requests_omit_supplier(self):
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

    def test_write_keeps_other_properties_and_does_not_retry_or_mutate_input(self):
        self.send.return_value.json.return_value = {"result": False, "message": "error"}
        data = {"bk_supplier_account": "nested", "bk_set_name": "bk_supplier_account"}
        for api in (self.cc.create_set, self.cc.create_module, self.cc.update_set, self.cc.update_module):
            with self.subTest(api=api.path):
                self.send.reset_mock()
                result = api({"bk_supplier_account": "0", "data": data})
                self.assertFalse(result["result"])
                self.send.assert_called_once()
                self.assertEqual(self.payload(), {"data": {"bk_set_name": "bk_supplier_account"}})
                self.assertEqual(data["bk_supplier_account"], "nested")

    def test_batch_update_host_preserves_ids_and_other_values(self):
        props = {"bk_supplier_account": None, "bk_host_name": "test"}
        update = [{"bk_host_id": 1, "properties": props}, {"bk_host_id": 2, "properties": {"bk_mem": 0}}]
        self.cc.batch_update_host(update=update)
        self.assertEqual(
            self.payload()["update"], [{"bk_host_id": 1, "properties": {"bk_host_name": "test"}}, update[1]]
        )
        self.assertIn("bk_supplier_account", props)

    def test_reject_empty_writes_including_one_invalid_row(self):
        for api, params in (
            (self.cc.update_host, {"data": {"bk_supplier_account": "0"}}),
            (
                self.cc.batch_update_host,
                {
                    "update": [
                        {"bk_host_id": 1, "properties": {"bk_host_name": "test"}},
                        {"bk_host_id": 2, "properties": {"bk_supplier_account": ""}},
                    ]
                },
            ),
        ):
            with self.subTest(api=api.path):
                result = api(params)
                self.assertFalse(result["result"])
                self.assertIn("bk_supplier_account", result["message"])
                self.send.assert_not_called()

    def test_projection_removes_only_supplier(self):
        fields = ["bk_host_id", "bk_supplier_account", "bk_host_name"]
        self.cc.list_biz_hosts_topo(fields=fields, condition={"bk_host_name": "bk_supplier_account"})
        self.assertEqual(
            self.payload(),
            {"fields": ["bk_host_id", "bk_host_name"], "condition": {"bk_host_name": "bk_supplier_account"}},
        )
        self.assertIn("bk_supplier_account", fields)

    def test_reject_supplier_filters_without_broadening_query(self):
        for params in [
            {"condition": {"bk_supplier_account": "0", "bk_set_name": "a"}},
            {
                "host_property_filter": {
                    "condition": "AND",
                    "rules": [
                        {
                            "condition": "OR",
                            "rules": [{"field": "bk_supplier_account", "operator": "equal", "value": "0"}],
                        }
                    ],
                }
            },
            {"fields": ["bk_supplier_account"]},
        ]:
            with self.subTest(params=params):
                result = self.cc.search_set(params)
                self.assertFalse(result["result"])
                self.assertIn("bk_supplier_account", result["message"])
                self.send.assert_not_called()

    @override_settings(OPEN_VER="other")
    def test_other_versions_preserve_nested_fields(self):
        params = {"condition": {"bk_supplier_account": "0"}, "fields": ["bk_supplier_account"]}
        self.cc.search_set(params)
        self.assertEqual(self.payload(), params)
        self.cc.update_set(data={"bk_supplier_account": "0"})
        self.assertEqual(self.payload(), {"data": {"bk_supplier_account": "0"}})

    @override_settings(OPEN_VER="other")
    def test_other_versions_keep_supplier(self):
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


@override_settings(OPEN_VER="enterprise")
class EnterpriseCCSupplierAccountTest(CCSupplierAccountTest):
    pass
