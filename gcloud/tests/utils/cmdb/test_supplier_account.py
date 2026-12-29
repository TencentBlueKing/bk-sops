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
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, TestCase, override_settings

from gcloud.core.models import Business, EnvironmentVariables, Project
from gcloud.utils.cmdb import get_template_supplier_account
from packages.bkapi.bk_cmdb.shortcuts import get_client_by_request, get_client_by_username
from pipeline_plugins.variables.collections.sites.open.cc import VarCmdbAttributeQuery


class SupplierAccountTest(TestCase):
    def setUp(self):
        Business.objects.create(tenant_id="a", cc_id=1, cc_owner="owner-a")
        Business.objects.create(tenant_id="default", cc_id=2, cc_owner="old")
        EnvironmentVariables.objects.create(key="BKAPP_DEFAULT_SUPPLIER_ACCOUNT", value="42")

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    def test_lookup_never_uses_another_tenant(self):
        self.assertEqual(get_template_supplier_account("a", 1), "owner-a")
        self.assertEqual(get_template_supplier_account("b", 1), "42")
        self.assertEqual(get_template_supplier_account("a", 2), "42")
        self.assertEqual(get_template_supplier_account("a", -1), "42")
        with self.assertRaises(ValueError):
            get_template_supplier_account(None, 2)

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    @patch("pipeline_plugins.variables.collections.sites.open.cc.get_business_host")
    def test_other_tenant_project_is_rejected_before_cmdb(self, query):
        project = Project.objects.create(tenant_id="a", name="A", from_cmdb=True, bk_biz_id=1)
        context = {"tenant_id": "b", "executor": "tester", "project_id": project.pk}
        with self.assertRaises(Project.DoesNotExist):
            VarCmdbAttributeQuery("var", "1.1.1.1", {}, context).get_value()
        query.assert_not_called()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    def test_legacy_task_without_tenant(self):
        self.assertEqual(get_template_supplier_account(None, 2), "old")


class CMDBRequestTest(TestCase):
    def setUp(self):
        self.client_api = get_client_by_username("tester", endpoint="http://localhost", stage="test")

    def test_sdk_preserves_path_headers_and_literal_values(self):
        body = {
            "bk_supplier_account": "old",
            "fields": ["bk_supplier_account", "bk_set_id"],
            "condition": {"bk_set_name": "bk_supplier_account"},
        }
        original = deepcopy(body)
        path = {"bk_supplier_account": "0", "bk_biz_id": 1}
        headers = {"X-Bk-Tenant-Id": "a"}
        with patch.object(self.client_api.session, "handle") as send:
            send.return_value.headers = {}
            self.client_api.api.search_set.request(
                body, path_params=path, headers=headers, params={"bk_supplier_account": "old", "page": 1}
            )
        request = send.call_args.kwargs
        self.assertEqual(request["path_params"], path)
        self.assertEqual(request["headers"], headers)
        self.assertEqual(request["params"], {"page": 1})
        self.assertEqual(request["json"], {"fields": ["bk_set_id"], "condition": body["condition"]})
        self.assertEqual(body, original)

    def test_request_factory_also_blocks_retired_filter(self):
        request = RequestFactory().get("/")
        request.user = SimpleNamespace(is_authenticated=True, username="tester")
        request.session = {}
        client = get_client_by_request(request, endpoint="http://localhost", stage="test")
        with patch.object(client.session, "handle") as send:
            with self.assertRaisesRegex(ValueError, "bk_supplier_account"):
                client.api.search_set(params={"condition": {"bk_supplier_account": 0}})
            send.assert_not_called()

    def test_nested_filters_and_empty_fields_do_not_send(self):
        with patch.object(self.client_api.session, "handle") as send:
            for body in (
                {"condition": {"bk_supplier_account": "0"}},
                {"host_property_filter": {"rules": [{"rules": [{"field": "bk_supplier_account"}]}]}},
                {"filter": [{"key": "bk_supplier_account"}]},
                {"filters": {"rules": [{"field": "bk_supplier_account"}]}},
                {"fields": ["bk_supplier_account"]},
            ):
                with self.subTest(body=body), self.assertRaisesRegex(ValueError, "bk_supplier_account"):
                    self.client_api.api.list_biz_hosts(body, path_params={"bk_biz_id": 1})
            send.assert_not_called()

    def test_empty_update_and_nested_data(self):
        with patch.object(self.client_api.session, "handle") as send:
            for body in ({"bk_set_id": 2, "bk_supplier_account": "0"}, {"data": {"bk_supplier_account": "0"}}):
                with self.assertRaisesRegex(ValueError, "bk_supplier_account"):
                    self.client_api.api.update_set(body)
            send.assert_not_called()

    def test_batch_update_does_not_mutate_input_or_send_partial_batch(self):
        body = {"update": [{"bk_host_id": 1, "properties": {"bk_supplier_account": "0", "name": "abc"}}]}
        original = deepcopy(body)
        with patch.object(self.client_api.session, "handle") as send:
            send.return_value.headers = {}
            self.client_api.api.batch_update_host.request(body)
            self.assertEqual(send.call_args.kwargs["json"]["update"][0]["properties"], {"name": "abc"})
            self.assertEqual(body, original)
            body["update"].append({"bk_host_id": 2, "properties": {"bk_supplier_account": "0"}})
            with self.assertRaisesRegex(ValueError, "bk_supplier_account"):
                self.client_api.api.batch_update_host(body)
            send.assert_called_once()
