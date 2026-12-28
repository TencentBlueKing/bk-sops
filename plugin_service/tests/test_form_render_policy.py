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
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from plugin_service import env as plugin_service_env
from plugin_service.api import _apply_plugin_form_render_policy

SAMPLE_RENDERFORM = "(function () { $.atoms.demo_plugin = [{ tag_code: 'name', type: 'input' }]; })();"
SAMPLE_INPUTS = {
    "type": "object",
    "properties": {"name": {"title": "Name", "type": "string"}},
}


class PluginFormRenderPolicyHelperTestCase(SimpleTestCase):
    def _build_detail_data(self):
        return {
            "version": "1.0.0",
            "inputs": SAMPLE_INPUTS,
            "forms": {"renderform": SAMPLE_RENDERFORM},
        }

    def test_default_mode_is_declarative_only(self):
        self.assertEqual(plugin_service_env.PLUGIN_SERVICE_RENDERFORM_MODE, "declarative_only")
        data = self._build_detail_data()
        with patch("plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_MODE", ""), patch(
            "plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_ALLOWLIST", frozenset({"demo_plugin"})
        ):
            result = _apply_plugin_form_render_policy("demo_plugin", data)

        self.assertEqual(result["forms"]["renderform"], "")
        self.assertEqual(result["inputs"], SAMPLE_INPUTS)

    def test_allowlist_mode_clears_renderform_when_plugin_not_allowlisted(self):
        data = self._build_detail_data()
        with patch("plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_MODE", "allowlist"), patch(
            "plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_ALLOWLIST", frozenset({"trusted_plugin"})
        ):
            result = _apply_plugin_form_render_policy("demo_plugin", data)

        self.assertEqual(result["forms"]["renderform"], "")
        self.assertEqual(result["inputs"], SAMPLE_INPUTS)

    def test_allowlist_mode_preserves_renderform_when_plugin_allowlisted(self):
        data = self._build_detail_data()
        with patch("plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_MODE", "allowlist"), patch(
            "plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_ALLOWLIST", frozenset({"demo_plugin"})
        ):
            result = _apply_plugin_form_render_policy("demo_plugin", data)

        self.assertEqual(result["forms"]["renderform"], SAMPLE_RENDERFORM)

    def test_declarative_only_mode_clears_renderform_even_when_in_allowlist(self):
        data = self._build_detail_data()
        with patch("plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_MODE", "declarative_only"), patch(
            "plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_ALLOWLIST", frozenset({"demo_plugin"})
        ):
            result = _apply_plugin_form_render_policy("demo_plugin", data)

        self.assertEqual(result["forms"]["renderform"], "")
        self.assertEqual(result["inputs"], SAMPLE_INPUTS)

    def test_compat_mode_preserves_renderform_without_allowlist(self):
        data = self._build_detail_data()
        with patch("plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_MODE", "compat"), patch(
            "plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_ALLOWLIST", frozenset()
        ):
            result = _apply_plugin_form_render_policy("demo_plugin", data)

        self.assertEqual(result["forms"]["renderform"], SAMPLE_RENDERFORM)

    def test_handles_missing_or_non_dict_forms(self):
        with patch("plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_MODE", "allowlist"), patch(
            "plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_ALLOWLIST", frozenset()
        ):
            self.assertIsNone(_apply_plugin_form_render_policy("demo_plugin", None))

            no_forms = {"version": "1.0.0", "inputs": SAMPLE_INPUTS}
            self.assertEqual(_apply_plugin_form_render_policy("demo_plugin", no_forms), no_forms)

            none_forms = {"version": "1.0.0", "forms": None}
            self.assertEqual(_apply_plugin_form_render_policy("demo_plugin", none_forms), none_forms)

            empty_forms = {"version": "1.0.0", "forms": {}}
            self.assertEqual(_apply_plugin_form_render_policy("demo_plugin", empty_forms), empty_forms)


class PluginDetailRenderPolicyViewTestCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="policy-user", tenant_id="tenant-a")
        self.client.force_login(self.user)
        self.login_patcher = patch(
            "blueapps.account.middlewares.LoginRequiredMiddleware.authenticate",
            return_value=self.user,
        )
        self.login_patcher.start()
        self.addCleanup(self.login_patcher.stop)

    def _mock_detail_response(self, forms=None):
        data = {
            "version": "1.0.0",
            "inputs": SAMPLE_INPUTS,
        }
        if forms is not None:
            data["forms"] = forms
        return {"result": True, "message": "", "data": data}

    @patch("plugin_service.api_decorators.PluginServiceApiClient")
    def test_get_plugin_detail_allowlist_miss_clears_renderform(self, client_cls):
        client_cls.return_value.get_detail.return_value = self._mock_detail_response(
            forms={"renderform": SAMPLE_RENDERFORM}
        )
        with patch("plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_MODE", "allowlist"), patch(
            "plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_ALLOWLIST", frozenset({"other_plugin"})
        ):
            response = self.client.get(
                "/plugin_service/detail/",
                {"plugin_code": "demo_plugin", "plugin_version": "1.0.0"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["result"])
        self.assertEqual(body["data"]["forms"]["renderform"], "")
        self.assertEqual(body["data"]["inputs"], SAMPLE_INPUTS)

    @patch("plugin_service.api_decorators.PluginServiceApiClient")
    def test_get_plugin_detail_allowlist_hit_keeps_renderform(self, client_cls):
        client_cls.return_value.get_detail.return_value = self._mock_detail_response(
            forms={"renderform": SAMPLE_RENDERFORM}
        )
        with patch("plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_MODE", "allowlist"), patch(
            "plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_ALLOWLIST", frozenset({"demo_plugin"})
        ):
            response = self.client.get(
                "/plugin_service/detail/",
                {"plugin_code": "demo_plugin", "plugin_version": "1.0.0"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["result"])
        self.assertEqual(body["data"]["forms"]["renderform"], SAMPLE_RENDERFORM)

    @patch("plugin_service.api_decorators.PluginServiceApiClient")
    def test_get_plugin_detail_declarative_only_clears_renderform(self, client_cls):
        client_cls.return_value.get_detail.return_value = self._mock_detail_response(
            forms={"renderform": SAMPLE_RENDERFORM}
        )
        with patch("plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_MODE", "declarative_only"), patch(
            "plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_ALLOWLIST", frozenset({"demo_plugin"})
        ):
            response = self.client.get(
                "/plugin_service/detail/",
                {"plugin_code": "demo_plugin", "plugin_version": "1.0.0"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["result"])
        self.assertEqual(body["data"]["forms"]["renderform"], "")

    @patch("plugin_service.api_decorators.PluginServiceApiClient")
    def test_get_plugin_detail_compat_keeps_renderform(self, client_cls):
        client_cls.return_value.get_detail.return_value = self._mock_detail_response(
            forms={"renderform": SAMPLE_RENDERFORM}
        )
        with patch("plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_MODE", "compat"), patch(
            "plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_ALLOWLIST", frozenset()
        ):
            response = self.client.get(
                "/plugin_service/detail/",
                {"plugin_code": "demo_plugin", "plugin_version": "1.0.0"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["result"])
        self.assertEqual(body["data"]["forms"]["renderform"], SAMPLE_RENDERFORM)

    @patch("plugin_service.api_decorators.PluginServiceApiClient")
    def test_get_plugin_detail_without_forms_dict_succeeds(self, client_cls):
        client_cls.return_value.get_detail.return_value = self._mock_detail_response(forms=None)
        with patch("plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_MODE", "allowlist"), patch(
            "plugin_service.api.env.PLUGIN_SERVICE_RENDERFORM_ALLOWLIST", frozenset()
        ):
            response = self.client.get(
                "/plugin_service/detail/",
                {"plugin_code": "demo_plugin", "plugin_version": "1.0.0"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["result"])
        self.assertNotIn("forms", body["data"])
        self.assertEqual(body["data"]["inputs"], SAMPLE_INPUTS)
