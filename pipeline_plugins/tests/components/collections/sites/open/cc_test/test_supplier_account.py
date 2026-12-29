# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community
Edition) available.
Copyright (C) 2017 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may copy of the License at
http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from django.test import TestCase
from mock import MagicMock, patch

from pipeline_plugins.components.collections.sites.open.cc.base import prepare_update_rows
from pipeline_plugins.components.collections.sites.open.cc.batch_update_host import v1_0 as batch_host
from pipeline_plugins.components.collections.sites.open.cc.host_custom_property_change import v1_0 as host_change
from pipeline_plugins.components.collections.sites.open.cc.update_set_service_status import v1_1 as set_status


class SupplierAccountTest(TestCase):
    def test_batch_update_preserves_other_values_and_original_input(self):
        for key in ("bk_host_innerip", "bk_set_name", "cc_module_select_text"):
            row = {key: "target", "bk_supplier_account": "1,2", "description": "bk_supplier_account"}
            self.assertEqual(prepare_update_rows([row], key), [{key: "target", "description": "bk_supplier_account"}])
            self.assertEqual(row["bk_supplier_account"], "1,2")
            with self.assertRaisesRegex(ValueError, "bk_supplier_account"):
                prepare_update_rows([row, {key: "target", "bk_supplier_account": "0", "description": ""}], key)

    @patch.object(batch_host, "get_client_by_username")
    def test_batch_host_request_excludes_supplier_before_expansion(self, get_client):
        service = batch_host.CCBatchUpdateHostService()
        service.get_host_list_with_cloud_id = MagicMock(return_value={"result": True, "data": [123]})
        update = get_client.return_value.api.batch_update_host
        update.return_value = {"result": True}
        row = {"bk_host_innerip": "1.1.1.1", "bk_supplier_account": "0,1", "bk_host_name": "test"}
        data = MagicMock()
        data.get_one_of_inputs.side_effect = {"cc_host_update_method": "auto", "cc_host_property_custom": [row]}.get
        self.assertTrue(service.plugin_execute(data, MagicMock()))
        update.assert_called_once()
        self.assertEqual(
            update.call_args[0][0], {"update": [{"bk_host_id": 123, "properties": {"bk_host_name": "test"}}]}
        )
        self.assertEqual(row["bk_supplier_account"], "0,1")

    @patch.object(host_change, "get_client_by_username")
    def test_host_rule_cannot_write_a_fabricated_value(self, get_client):
        service = host_change.CCHostCustomPropertyChangeService()
        for kind in (service.FileCode.host_rule, service.FileCode.set_rule, service.FileCode.module_rule):
            data = MagicMock()
            rule = {"field_rule_code": kind, "field_content": "bk_supplier_account", "field_order": 1}
            data.get_one_of_inputs.side_effect = {"cc_hostname_rule": [rule], "cc_custom_property": "name"}.get
            self.assertFalse(service.plugin_execute(data, MagicMock()))
            self.assertIn("bk_supplier_account", str(data.set_outputs.call_args[0][1]))
        get_client.return_value.api.batch_update_host.assert_not_called()

    @patch.object(set_status, "get_client_by_username")
    def test_set_status_rejects_retired_filter(self, get_client):
        data = MagicMock()
        data.get_one_of_inputs.side_effect = {
            "set_list": "0",
            "set_select_method": "custom",
            "set_attr_id": "bk_supplier_account",
        }.get
        self.assertFalse(set_status.CCUpdateSetServiceStatusService().plugin_execute(data, MagicMock()))
        get_client.return_value.api.search_set.assert_not_called()
        get_client.return_value.api.update_set.assert_not_called()
