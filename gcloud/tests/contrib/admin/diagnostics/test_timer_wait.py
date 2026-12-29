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
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.utils.module_loading import import_string
from pipeline.eri.models import ExecutionData, Node

from gcloud.tests.contrib.admin.diagnostics.test_supplement import DiagnosticsDataMixin


class TimerWaitTest(DiagnosticsDataMixin, TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 29, 10, tzinfo=timezone.utc)
        self.state = SimpleNamespace(node_id="timer", started_time=self.now - timedelta(hours=1))
        self.resolve = import_string(settings.PIPELINE_DIAGNOSTICS_POLL_WAIT_RESOLVER)
        Node.objects.create(node_id="timer", detail=json.dumps({"code": "sleep_timer"}))

    def waiting(self, timing, serializer="json"):
        ExecutionData.objects.update_or_create(
            node_id="timer",
            defaults={"inputs_serializer": serializer, "inputs": json.dumps({"bk_timing": timing})},
        )
        with patch("django.utils.timezone.now", return_value=self.now):
            return self.resolve("root", self.state)

    def test_relative_timer_uses_current_node_start(self):
        self.assertTrue(self.waiting("259200"))
        self.assertFalse(self.waiting(3600))
        self.assertFalse(self.waiting(100))
        self.state.started_time = None
        self.assertFalse(self.waiting("259200"))

    def test_local_timer_requires_project_zone(self):
        self.assertFalse(self.waiting("2026-12-29 18:30:00"))
        project = self.create_task("root").project
        project.time_zone = "Asia/Shanghai"
        project.save(update_fields=["time_zone"])
        self.assertTrue(self.waiting("2026-12-29 18:30:00"))
        self.assertFalse(self.waiting("2026-12-29 17:59:59"))

    def test_explicit_offset_and_untrusted_inputs(self):
        self.assertTrue(self.waiting("2026-12-29 18:30:00+0800"))
        self.assertFalse(self.waiting("2026-12-29 18:30:00+0900"))
        self.assertFalse(self.waiting("bad"))
        self.assertFalse(self.waiting("259200", serializer="pickle"))
        for raw in ("invalid", "[]", "null"):
            ExecutionData.objects.filter(node_id="timer").update(inputs=raw, inputs_serializer="json")
            self.assertFalse(self.resolve("root", self.state))
        Node.objects.filter(node_id="timer").update(detail=json.dumps({"code": "other"}))
        self.assertFalse(self.waiting("259200"))
