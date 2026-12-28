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
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from gcloud.plugin_gateway.models import PluginGatewaySourceConfig
from gcloud.plugin_gateway.services.execution import PluginGatewayExecutionService


class BindPluginGatewayAppsTest(TestCase):
    def setUp(self):
        self.source = PluginGatewaySourceConfig.objects.create(source_key="source", display_name="source")
        PluginGatewaySourceConfig.objects.create(source_key="disabled", display_name="disabled", is_enabled=False)

    def run_command(self, *args):
        output = StringIO()
        call_command("bind_plugin_gateway_apps", *args, stdout=output)
        return output.getvalue()

    def test_preview_and_apply_only_explicit_callers_once(self):
        self.assertEqual(self.run_command().strip(), "待绑定来源 source")
        args = ["--source", "source", "--app-code", "app-b", "--app-code", "app-a"]
        self.run_command(*args)
        self.source.refresh_from_db()
        self.assertEqual(self.source.allowed_app_codes, [])
        self.run_command(*args, "--apply")
        self.source.refresh_from_db()
        self.assertEqual(self.source.allowed_app_codes, ["app-a", "app-b"])
        PluginGatewayExecutionService.validate_source_caller(self.source, "app-a")
        with self.assertRaises(PermissionError):
            PluginGatewayExecutionService.validate_source_caller(self.source, "other")
        self.assertIn("跳过", self.run_command(*args, "--apply"))
        with self.assertRaises(CommandError):
            self.run_command("--source", "source", "--app-code", "other", "--apply")
        self.source.refresh_from_db()
        self.assertEqual(self.source.allowed_app_codes, ["app-a", "app-b"])
        self.assertEqual(self.run_command(), "")

    def test_rejects_missing_binding_and_disabled_or_unknown_sources(self):
        for args in (
            [],
            ["--source", "source"],
            ["--source", "source", "--app-code", " "],
            ["--source", "disabled", "--app-code", "app"],
            ["--source", "unknown", "--app-code", "app"],
        ):
            with self.subTest(args=args), self.assertRaises(CommandError):
                self.run_command(*args, "--apply")
        self.assertFalse(PluginGatewaySourceConfig.objects.exclude(allowed_app_codes=[]).exists())
