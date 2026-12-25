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
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings

from packages.blueking.component.client import ComponentClient
from pipeline_plugins.components.collections.sites.open.cc.batch_update_set import v1_0 as batch_set
from pipeline_plugins.components.collections.sites.open.cc.host_custom_property_change import v1_0 as host_property
from pipeline_plugins.components.collections.sites.open.cc.update_host import legacy as update_host
from pipeline_plugins.components.collections.sites.open.cc.update_set_service_status import v1_1 as set_status


@override_settings(OPEN_VER="community")
class SupplierAccountFlowTest(SimpleTestCase):
    def setUp(self):
        self.parent = MagicMock()
        self.parent.inputs.biz_cc_id = 3
        self.parent.get_one_of_inputs.side_effect = {"executor": "test", "bk_biz_id": 3, "biz_cc_id": 3}.get
        self.data = MagicMock()
        self.client_cc = ComponentClient()
        self.client_cc.request = MagicMock()
        self.client_cc.request.return_value.status_code = 200
        self.client_cc.request.return_value.json.return_value = {"result": True, "data": [], "message": ""}

    def assert_rejected(self, plugin, service, inputs):
        self.data.get_one_of_inputs.side_effect = inputs.get
        service.logger = MagicMock()
        with patch.object(plugin, "get_client_by_user", return_value=self.client_cc), patch.object(
            plugin, "supplier_account_for_business", return_value="0"
        ):
            self.assertFalse(service.plugin_execute(self.data, self.parent))
        key, message = self.data.set_outputs.call_args[0]
        self.assertEqual(key, "ex_data")
        self.assertIn("bk_supplier_account", str(message))

    def test_set_filter_cannot_be_silently_dropped(self):
        self.assert_rejected(
            set_status,
            set_status.CCUpdateSetServiceStatusService(),
            {"set_list": "0", "set_select_method": "custom", "set_attr_id": "bk_supplier_account", "set_status": "1"},
        )
        self.client_cc.request.assert_not_called()

    def test_set_name_is_only_a_lookup_key(self):
        self.assert_rejected(
            batch_set,
            batch_set.CCBatchUpdateSetService(),
            {"cc_set_update_data": [{"bk_set_name": "test", "bk_supplier_account": "0"}]},
        )
        self.client_cc.request.assert_called_once()
        self.assertIn("search_object_attribute", self.client_cc.request.call_args[0][1])

    def test_no_empty_host_update(self):
        service = update_host.CCUpdateHostService()
        with patch.object(service, "get_host_list_with_cloud_id", return_value={"result": True, "data": ["101"]}):
            self.assert_rejected(
                update_host,
                service,
                {"cc_host_ip": "-1:127.0.0.1", "cc_host_property": "bk_supplier_account", "cc_host_prop_value": "0"},
            )
        self.client_cc.request.assert_called_once()
        self.assertIn("search_object_attribute", self.client_cc.request.call_args[0][1])

    def test_property_rule_must_not_write_partial_values(self):
        for source in ("1", "2", "3"):
            with self.subTest(source=source):
                self.assert_rejected(
                    host_property,
                    host_property.CCHostCustomPropertyChangeService(),
                    {
                        "cc_custom_property": "bk_host_name",
                        "cc_hostname_rule": [
                            {"field_rule_code": "6", "field_content": "prefix", "field_order": 1},
                            {"field_rule_code": source, "field_content": "bk_supplier_account", "field_order": 2},
                        ],
                    },
                )
                self.client_cc.request.assert_not_called()


@override_settings(OPEN_VER="enterprise")
class EnterpriseSupplierAccountFlowTest(SupplierAccountFlowTest):
    pass
