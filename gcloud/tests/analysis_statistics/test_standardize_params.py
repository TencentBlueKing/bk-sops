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
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from gcloud.constants import AE
from gcloud.contrib.analysis import decorators

DECORATORS_MODULE = "gcloud.contrib.analysis.decorators"


class StandardizeParamsTestCase(SimpleTestCase):
    """SOPS-10：统计查询的 conditions 不得覆盖租户/软删除条件，也不得透传任意 ORM 查询键。"""

    def _request(self, conditions, group_by=AE.project_id, tenant_id="tenant-a"):
        body = json.dumps({"conditions": conditions, "group_by": group_by, "pageIndex": 1, "limit": 10})
        return SimpleNamespace(body=body.encode("utf-8"), user=SimpleNamespace(username="tester", tenant_id=tenant_id))

    def _run(self, conditions, group_by=AE.project_id, tenant_id="tenant-a"):
        captured = {}

        @decorators.standardize_params
        def view(group_by, filters, page_index, limit):
            captured.update(filters)
            return True, {"total": 0, "groups": []}

        with patch.object(decorators, "bk_audit_add_event"):
            response = view(self._request(conditions, group_by, tenant_id))
        return response, captured

    def _payload(self, response):
        return json.loads(response.content.decode("utf-8"))

    def test_tenant_filter_is_forced_when_conditions_is_empty(self):
        response, filters = self._run({})

        self.assertTrue(self._payload(response)["result"])
        self.assertEqual(filters["project__tenant_id"], "tenant-a")
        self.assertFalse(filters["is_deleted"])

    def test_allowed_conditions_are_merged(self):
        response, filters = self._run({"category": "Ops", "project_id": 7, "order_by": "create_time"})

        self.assertTrue(self._payload(response)["result"])
        self.assertEqual(filters["category"], "Ops")
        self.assertEqual(filters["project_id"], 7)
        self.assertEqual(filters["order_by"], "create_time")
        self.assertEqual(filters["project__tenant_id"], "tenant-a")

    def test_tenant_override_is_rejected(self):
        response, filters = self._run({"project__tenant_id": "tenant-b"})

        payload = self._payload(response)
        self.assertFalse(payload["result"])
        self.assertIn("project__tenant_id", payload["message"])
        self.assertEqual(filters, {})

    def test_tenant_override_with_empty_value_is_rejected(self):
        response, filters = self._run({"project__tenant_id": ""})

        self.assertFalse(self._payload(response)["result"])
        self.assertEqual(filters, {})

    def test_empty_user_tenant_is_rejected(self):
        # 空字符串租户会被 produce_filter 丢弃，导致租户过滤消失，必须在入口拒绝。
        response, filters = self._run({}, tenant_id="")

        payload = self._payload(response)
        self.assertFalse(payload["result"])
        self.assertIn("tenant is empty", payload["message"])
        self.assertEqual(filters, {})

    def test_soft_delete_override_is_rejected(self):
        response, _ = self._run({"is_deleted": True})

        payload = self._payload(response)
        self.assertFalse(payload["result"])
        self.assertIn("is_deleted", payload["message"])

    def test_cross_table_lookup_key_is_rejected(self):
        response, filters = self._run({"pipeline_instance__creator": "admin"})

        payload = self._payload(response)
        self.assertFalse(payload["result"])
        self.assertIn("pipeline_instance__creator", payload["message"])
        self.assertEqual(filters, {})

    def test_all_invalid_keys_are_reported(self):
        response, _ = self._run({"is_deleted": True, "pipeline_template__creator": "admin"})

        message = self._payload(response)["message"]
        self.assertIn("is_deleted", message)
        self.assertIn("pipeline_template__creator", message)

    def test_non_dict_conditions_is_still_rejected(self):
        response, filters = self._run(["category"])

        self.assertFalse(self._payload(response)["result"])
        self.assertEqual(filters, {})
