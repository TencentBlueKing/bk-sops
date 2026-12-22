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

from gcloud.contrib.analysis.decorators import standardize_params


def _make_request(body, tenant_id="tenant-a", username="alice"):
    return SimpleNamespace(
        user=SimpleNamespace(username=username, tenant_id=tenant_id),
        body=json.dumps(body),
    )


class StandardizeParamsTestCase(SimpleTestCase):
    @patch("gcloud.contrib.analysis.decorators.bk_audit_add_event")
    def test_rejects_empty_tenant_id(self, _mock_event):
        called = False

        @standardize_params
        def _view(*args):
            nonlocal called
            called = True
            return True, {}

        resp = _view(_make_request({"group_by": "category", "conditions": {}}, tenant_id=""))
        self.assertFalse(json.loads(resp.content)["result"])
        self.assertFalse(called)

    @patch("gcloud.contrib.analysis.decorators.bk_audit_add_event")
    def test_rejects_unsupported_condition_keys(self, _mock_event):
        called = False

        @standardize_params
        def _view(*args):
            nonlocal called
            called = True
            return True, {}

        for bad_conditions in (
            {"project__tenant_id": "other-tenant"},
            {"is_deleted": True},
            {"pipeline_instance__creator__icontains": "a"},
        ):
            resp = _view(_make_request({"group_by": "category", "conditions": bad_conditions}))
            self.assertFalse(json.loads(resp.content)["result"])
            self.assertFalse(called)

    @patch("gcloud.contrib.analysis.decorators.bk_audit_add_event")
    def test_rejects_invalid_group_by(self, _mock_event):
        @standardize_params
        def _view(*args):
            return True, {}

        resp = _view(_make_request({"group_by": "invalid_dimension", "conditions": {}}))
        self.assertFalse(json.loads(resp.content)["result"])

    @patch("gcloud.contrib.analysis.decorators.bk_audit_add_event")
    def test_enforces_tenant_and_is_deleted_after_conditions_merge(self, _mock_event):
        captured = {}

        @standardize_params
        def _view(group_by, filters, page_index, limit):
            captured["group_by"] = group_by
            captured["filters"] = filters
            return True, {"ok": True}

        resp = _view(
            _make_request(
                {"group_by": "category", "conditions": {"category": "OpsServices", "project_id": 1}},
                tenant_id="tenant-a",
            )
        )
        self.assertTrue(json.loads(resp.content)["result"])
        self.assertEqual(captured["filters"]["project__tenant_id"], "tenant-a")
        self.assertFalse(captured["filters"]["is_deleted"])
        self.assertEqual(captured["filters"]["category"], "OpsServices")
