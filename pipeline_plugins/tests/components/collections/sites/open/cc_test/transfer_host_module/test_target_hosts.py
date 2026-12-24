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

from django.test import SimpleTestCase

from gcloud.conf import settings
from gcloud.utils import cmdb
from pipeline_plugins.components.collections.sites.open.cc.transfer_host_module import legacy, v1_0
from pipeline_plugins.components.utils.sites.open import utils


def host(cloud, host_id, ip="127.0.0.1"):
    return {"host": {"bk_cloud_id": cloud, "bk_host_id": host_id, "bk_host_innerip": ip}, "set": [], "module": []}


class TransferTargetTest(SimpleTestCase):
    def check_transfer(self, raw, hosts, expected_ids, ipv6=False):
        for plugin in (legacy, v1_0):
            with self.subTest(version=plugin.__name__, targets=raw, ipv6=ipv6):
                parent = MagicMock()
                parent.inputs.biz_cc_id = 3
                parent.get_one_of_inputs.side_effect = {"executor": "test"}.get
                data = MagicMock()
                data.get_one_of_inputs.side_effect = {
                    "cc_host_ip": raw,
                    "cc_module_select": ["module_2"],
                    "cc_module_select_method": "topo",
                    "cc_module_select_topo": ["module_2"],
                    "cc_is_increment": "false",
                }.get
                client = MagicMock()
                transfer = client.cc.transfer_host_module
                transfer.return_value = {"result": True}
                with patch.object(settings, "ENABLE_IPV6", ipv6), patch.object(
                    plugin, "get_client_by_user", return_value=client
                ), patch.object(plugin, "supplier_account_for_business", return_value="0"), patch.object(
                    utils, "supplier_account_for_business", return_value="0"
                ), patch.object(
                    cmdb, "get_business_host_topo", return_value=hosts
                ):
                    result = plugin.CCTransferHostModuleService().plugin_execute(data, parent)

                if expected_ids:
                    self.assertTrue(result)
                    transfer.assert_called_once()
                    params = transfer.call_args[0][0]
                    self.assertEqual(params["bk_host_id"], expected_ids)
                    self.assertEqual(params["bk_module_id"], [2])
                    self.assertFalse(params["is_increment"])
                else:
                    transfer.assert_not_called()
                    self.assertFalse(result)
                    key, message = data.set_outputs.call_args[0]
                    self.assertEqual(key, "ex_data")
                    self.assertTrue(message)

    def test_existing_plain_and_qualified_targets(self):
        for ipv6 in (False, True):
            self.check_transfer("127.0.0.1", [host(1, 101)], [101], ipv6)
            for cloud in (-1, 90000001, 0):
                hosts = [host(cloud, 101), host(1, 102)]
                self.check_transfer(f"{cloud}:127.0.0.1", hosts, [101], ipv6)
                self.check_transfer(f"{cloud}:127.0.0.1,1:127.0.0.1", hosts, [101, 102], ipv6)

    def test_cloud_first_does_not_expand_to_plain_ip(self):
        self.check_transfer("1:127.0.0.1,127.0.0.1", [host(1, 101), host(2, 102)], [101])
        self.check_transfer("1:127.0.0.1,127.0.0.2", [host(1, 101), host(2, 102, "127.0.0.2")], [])

    def test_incomplete_targets_never_transfer(self):
        for ipv6 in (False, True):
            self.check_transfer("-1:127.0.0.1,1:127.0.0.1", [host(1, 101)], [], ipv6)
            self.check_transfer("90000001:127.0.0.1", [host(-1, 101)], [], ipv6)
            self.check_transfer("127.0.0.1,127.0.0.2", [host(1, 101), host(2, 102)], [], ipv6)
            self.check_transfer("", [], [], ipv6)

    def test_multiple_ips_on_one_host(self):
        self.check_transfer("1:127.0.0.1,1:127.0.0.2", [host(1, 101, "127.0.0.1,127.0.0.2")], [101])

    def test_existing_ipv6_and_host_id_targets(self):
        target = host(-1, 101)
        target["host"]["bk_host_innerip_v6"] = "2001:0db8:0000:0000:0000:0000:0000:0001"
        for raw in ("2001:db8::1", "-1:[2001:db8::1]", "101"):
            self.check_transfer(raw, [target], [101], ipv6=True)
        for raw in ("90000001:[2001:db8::1]", "101,102", "102"):
            self.check_transfer(raw, [target], [], ipv6=True)

    def test_existing_topology_targets(self):
        target = host(0, 101)
        target["set"] = [{"bk_set_id": 1, "bk_set_name": "set_1"}]
        target["module"] = [{"bk_module_id": 2, "bk_module_name": "module_2"}]
        self.check_transfer("set_1|module_2|127.0.0.1", [target], [101])
        self.check_transfer("set_1|module_2|127.0.0.1,set_1|module_3|127.0.0.1", [target], [])
