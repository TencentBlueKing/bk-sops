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

from gcloud.utils import cmdb
from gcloud.utils.ip import extract_ip_from_ip_str, get_plat_ip_by_regex
from pipeline_plugins.components.collections.sites.open.cc.base import CCPluginIPMixin
from pipeline_plugins.components.collections.sites.open.job import ipv6_base
from pipeline_plugins.components.utils.sites.open import utils
from pipeline_plugins.components.utils.sites.open.utils import cc_get_ips_info_by_str, cc_get_ips_info_by_str_ipv6

IP = "127.0.0.1"
IPV6 = "2001:0db8:0000:0000:0000:0000:0000:0001"
CLOUD_IDS = (-1, 1, 0, 90000001)


def host(cloud_id):
    return {
        "bk_cloud_id": cloud_id,
        "bk_host_id": 101 + CLOUD_IDS.index(cloud_id),
        "bk_host_innerip": IP,
        "bk_host_innerip_v6": IPV6,
    }


class CloudIPTestCase(SimpleTestCase):
    def test_extract_mixed_targets(self):
        targets = [f"{cid}:{IP}" for cid in CLOUD_IDS]
        ips = ",".join(targets)
        self.assertEqual(
            get_plat_ip_by_regex(ips),
            [{"bk_cloud_id": cid, "ip": IP} for cid in CLOUD_IDS],
        )
        ipv6, ipv4, ids, cloud_v4, cloud_v6 = extract_ip_from_ip_str(
            f"{ips},-1:[2001:db8::1],90000001:[2001:db8::1],127.0.0.2,123"
        )
        self.assertEqual((ipv6, ipv4, ids), ([], ["127.0.0.2"], [123]))
        self.assertCountEqual(cloud_v4, targets)
        self.assertCountEqual(cloud_v6, [f"-1:[{IPV6}]", f"90000001:[{IPV6}]"])

    @patch.object(utils, "supplier_account_for_business", return_value=0)
    @patch.object(cmdb, "get_business_host_topo")
    def test_cc_matches_only_requested_cloud(self, get_topo, _):
        hosts = [host(cid) for cid in CLOUD_IDS] + [{"bk_host_id": 105, "bk_host_innerip": IP}]
        topo = [{"host": h, "set": [], "module": []} for h in hosts]
        get_topo.side_effect = lambda **kwargs: topo if kwargs.get("ip_list") else []
        for lookup in (cc_get_ips_info_by_str, cc_get_ips_info_by_str_ipv6):
            for cid in CLOUD_IDS:
                with self.subTest(lookup=lookup.__name__, cloud=cid):
                    result = lookup("user", 3, f"{cid}:{IP}")
                    self.assertEqual([i["HostID"] for i in result["ip_result"]], [host(cid)["bk_host_id"]])

    @patch.object(utils, "supplier_account_for_business", return_value=0)
    @patch.object(cmdb, "get_business_host_topo")
    def test_cloud_filter_survives_leading_plain_ip(self, get_topo, _):
        hosts = [host(1), host(-1), dict(host(0), bk_host_innerip="127.0.0.2")]
        get_topo.return_value = [{"host": h, "set": [], "module": []} for h in hosts]
        result = cc_get_ips_info_by_str("user", 3, f"127.0.0.2, -1:{IP}")
        self.assertCountEqual([i["Source"] for i in result["ip_result"]], [0, -1])

    @patch.object(utils, "supplier_account_for_business", return_value=0)
    @patch.object(cmdb, "get_business_host_topo")
    def test_existing_cloud_does_not_mask_missing_cloud(self, get_topo, _):
        topo = [{"host": host(1), "set": [], "module": []}]
        get_topo.side_effect = lambda **kwargs: topo if kwargs.get("ip_list") else []
        for lookup in (cc_get_ips_info_by_str, cc_get_ips_info_by_str_ipv6):
            with self.subTest(lookup=lookup.__name__):
                result = lookup("user", 3, f"-1:{IP},1:{IP}")
                self.assertTrue(result["invalid_ip"])

    @patch.object(utils, "supplier_account_for_business", return_value=0)
    @patch.object(cmdb, "get_business_host_topo")
    def test_cc_ipv6_requires_explicit_unambiguous_cloud(self, get_topo, _):
        missing_id = {"bk_host_id": 105, "bk_host_innerip_v6": IPV6}
        for hosts, expected in (
            ([host(1), missing_id], []),
            ([host(1), missing_id, host(-1)], [101]),
            ([host(-1), dict(host(-1), bk_host_id=106)], []),
        ):
            with self.subTest(expected=expected):
                topo = [{"host": h, "set": [], "module": []} for h in hosts]
                get_topo.side_effect = [[], topo, []]
                result = cc_get_ips_info_by_str_ipv6("user", 3, "-1:[2001:db8::1]")
                self.assertEqual(result["result"], bool(expected))
                self.assertEqual([i["HostID"] for i in result["ip_result"]], expected)

    @patch.object(ipv6_base.settings, "ENABLE_IPV6", False)
    @patch.object(cmdb, "get_business_host")
    def test_host_operations_query_cc_by_ip_and_cloud(self, get_hosts):
        for cid in CLOUD_IDS:
            with self.subTest(cloud=cid):
                get_hosts.return_value = [host(cid)]
                result = CCPluginIPMixin().get_host_list("user", 3, f"{cid}:{IP}", 0)
                self.assertEqual(get_hosts.call_args.args[-2:], ([IP], cid))
                self.assertEqual(result["data"], [str(host(cid)["bk_host_id"])])

    @patch.object(cmdb, "get_business_host_topo", return_value=[])
    def test_fault_host_lookup_includes_cloud_filter(self, get_topo):
        for value, field, ip, cid in (
            ("-1:" + IP, "bk_host_innerip", IP, -1),
            ("90000001:[2001:db8::1]", "bk_host_innerip_v6", IPV6, 90000001),
        ):
            with self.subTest(value=value), patch.object(ipv6_base.settings, "ENABLE_IPV6", field.endswith("_v6")):
                CCPluginIPMixin().get_host_topo("user", 3, 0, ["bk_host_id"], value)
                filters = get_topo.call_args.kwargs["property_filters"]["host_property_filter"]
                self.assertEqual(filters["condition"], "AND")
                self.assertEqual(
                    {rule["field"]: rule["value"] for rule in filters["rules"]}, {field: [ip], "bk_cloud_id": cid}
                )

    def job_target(self, value):
        return ipv6_base.GetJobTargetServerMixin().get_target_server_hybrid_with_host_id(
            "user", 3, MagicMock(), value, MagicMock()
        )

    @patch.object(ipv6_base.settings, "ENABLE_IPV6", False)
    def test_job_ip_list_preserves_cloud_ids(self):
        result = self.job_target(",".join(f"{cid}:{IP}" for cid in CLOUD_IDS))
        self.assertEqual(result, (True, {"ip_list": [{"ip": IP, "bk_cloud_id": cid} for cid in CLOUD_IDS]}))

    @patch.object(ipv6_base.settings, "ENABLE_IPV6", True)
    @patch.object(ipv6_base, "supplier_account_for_business", return_value=0)
    @patch.object(cmdb, "get_business_host_ipv6")
    @patch.object(cmdb, "get_business_host")
    def test_job_host_ids_do_not_cross_clouds(self, get_v4, get_v6, _):
        get_v4.return_value = get_v6.return_value = [host(cid) for cid in CLOUD_IDS]
        for cid in CLOUD_IDS:
            for address in (IP, "[2001:db8::1]"):
                with self.subTest(cloud=cid, address=address):
                    self.assertEqual(
                        self.job_target(f"{cid}:{address}"), (True, {"host_id_list": [host(cid)["bk_host_id"]]})
                    )

    @patch.object(ipv6_base.settings, "ENABLE_IPV6", True)
    @patch.object(ipv6_base, "supplier_account_for_business", return_value=0)
    @patch.object(cmdb, "get_business_set_host", return_value=[host(1)])
    @patch.object(cmdb, "get_business_host", return_value=[host(1)])
    def test_job_missing_unassigned_host_fails_even_if_cloud_one_matches(self, get_biz, get_all, _):
        self.assertEqual(self.job_target(f"-1:{IP}"), (False, {}))
        get_all.assert_called_once()
