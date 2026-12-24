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

from unittest import TestCase
from unittest.mock import Mock

from packages.blueking.component.apis.cc import CollectionsCC


class CCSupplierAccountTest(TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.get_bk_api_ver.return_value = "v2"
        response = self.client.request.return_value
        response.status_code = 200
        response.json.return_value = {"result": True, "message": "", "data": {}}
        self.cc = CollectionsCC(self.client)

    def test_default_account_is_omitted_without_changing_caller_data(self):
        for api in [self.cc.search_object_attribute, self.cc.search_dynamic_group, self.cc.list_biz_hosts]:
            with self.subTest(api=api.path):
                params = {"bk_biz_id": 3, "bk_supplier_account": "0"}
                api(params)
                self.assertEqual(self.client.request.call_args.kwargs["data"], {"bk_biz_id": 3})
                self.assertEqual(params["bk_supplier_account"], "0")

    def test_get_query_and_keyword_arguments(self):
        self.cc.get_mainline_object_topo(bk_biz_id=3, bk_supplier_account=0)
        self.assertEqual(self.client.request.call_args.kwargs["params"], {"bk_biz_id": 3})

    def test_no_retry_or_recursive_deletion_on_write_failure(self):
        self.client.request.return_value.json.return_value = {"result": False, "message": "error"}
        data = {"bk_supplier_account": "nested"}
        result = self.cc.update_set({"bk_supplier_account": "0", "data": data})
        self.assertFalse(result["result"])
        self.client.request.assert_called_once()
        self.assertEqual(self.client.request.call_args.kwargs["data"], {"data": data})

    def test_explicit_supplier_is_kept_for_legacy_esb_headers(self):
        self.cc.search_object_attribute({"bk_obj_id": "set"}, bk_supplier_account="legacy")
        self.assertEqual(
            self.client.request.call_args.kwargs["data"], {"bk_obj_id": "set", "bk_supplier_account": "legacy"}
        )

    def test_legacy_supplier_for_routing(self):
        for api in [
            self.cc.search_business,
            self.cc.search_set,
            self.cc.search_module,
            self.cc.get_biz_internal_module,
        ]:
            with self.subTest(api=api.path):
                for account in ["0", "legacy"]:
                    api(bk_supplier_account=account)
                    sent = self.client.request.call_args.kwargs
                    self.assertEqual(sent["params"] or sent["data"], {"bk_supplier_account": account})
