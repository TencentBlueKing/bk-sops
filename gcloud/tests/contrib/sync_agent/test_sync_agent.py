# -*- coding: utf-8 -*-
import io
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml
from bkai_init import BkaiInit
from django.template import Context, Engine

from gcloud.contrib.sync_agent.management.commands import sync_agent

ROOT = Path(__file__).resolve().parents[4]


class SyncAgentSwitchTest(unittest.TestCase):
    @patch.object(sync_agent, "BkaiInit")
    def test_disabled_or_unknown_values_never_initialize_remote_client(self, initializer):
        for value in (None, "", "0", "false", "False", " FALSE ", "no", "off", "unexpected"):
            with self.subTest(value=value), patch.dict(os.environ, {}, clear=True):
                if value is not None:
                    os.environ["BKAI_SYNC_ENABLED"] = value
                stdout = io.StringIO()
                sync_agent.Command(stdout=stdout).handle()
                initializer.assert_not_called()
                self.assertIn("已跳过", stdout.getvalue())

    @patch.object(sync_agent, "BkaiInit", autospec=True)
    def test_explicit_true_values_sync_once(self, initializer):
        settings = SimpleNamespace(
            BK_API_URL_TMPL="https://{api_name}.example.com",
            BK_APIGW_STAGE_NAME="prod",
            APP_CODE="example-app",
            SECRET_KEY="test-only",
            BASE_DIR=str(ROOT),
            ENABLE_MULTI_TENANT_MODE=False,
        )
        for value in ("1", "true", "True", " TRUE ", "yes", "on"):
            with self.subTest(value=value), patch.dict(os.environ, {"BKAI_SYNC_ENABLED": value}, clear=True):
                initializer.reset_mock()
                with patch.object(sync_agent, "settings", settings):
                    sync_agent.Command(stdout=io.StringIO()).handle()
                self.assertIs(initializer.call_args.kwargs["multi_tenant_mode"], False)
                self.assertEqual(initializer.call_args.kwargs["space"], "system-bkaidev")
                self.assertEqual(initializer.call_args.kwargs["variables"]["GENERATE_TYPE"], "space")
                self.assertNotIn("username", initializer.call_args.kwargs)
                initializer.return_value.plan.assert_called_once_with(
                    str(ROOT / "ai-agent/bkai.yaml"), publish=True, publish_config_only=False
                )
                initializer.return_value.sync.assert_called_once_with(
                    str(ROOT / "ai-agent/bkai.yaml"), publish=True, publish_config_only=False
                )

    @patch.object(sync_agent, "BkaiInit", autospec=True)
    def test_multi_tenant_uses_configured_tenant_and_global_scope(self, initializer):
        settings = SimpleNamespace(
            BK_API_URL_TMPL="https://{api_name}.example.com",
            BK_APIGW_STAGE_NAME="prod",
            APP_CODE="example-app",
            SECRET_KEY="test-only",
            BASE_DIR=str(ROOT),
            ENABLE_MULTI_TENANT_MODE=True,
        )
        env = {"BKAI_SYNC_ENABLED": "1", "BKAI_TENANT_ID": "example"}
        with patch.dict(os.environ, env, clear=True), patch.object(sync_agent, "settings", settings):
            sync_agent.Command(stdout=io.StringIO()).handle()

        options = initializer.call_args.kwargs
        self.assertIs(options["multi_tenant_mode"], True)
        self.assertEqual(options["tenant_id"], "example")
        self.assertEqual(options["space"], "system-bkaidev")
        self.assertEqual(options["variables"]["GENERATE_TYPE"], "global")


class AgentPackageSafetyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.agent = yaml.safe_load((ROOT / "ai-agent/agents/ai-sops.yaml").read_text())
        definition = (ROOT / "gcloud/apigw/management/commands/data/api-definition.yml").read_text()
        template = Engine().from_string(definition)
        cls.gateway = yaml.safe_load(template.render(Context({"settings": {"SYNC_APIGW_MCP_SERVERS": True}})))
        cls.legacy = yaml.safe_load(template.render(Context({"settings": {"SYNC_APIGW_MCP_SERVERS": False}})))

    def test_legacy_stage_preserves_gateway_release_but_does_not_submit_mcp(self):
        self.assertEqual(self.gateway["spec_version"], 2)
        self.assertNotIn("spec_version", self.legacy)
        self.assertNotIn("stages", self.legacy)
        self.assertEqual(self.legacy["stage"]["proxy_http"]["timeout"], 120)
        self.assertEqual(self.legacy["stage"]["vars"], self.gateway["stages"][0]["vars"])
        for key in ("resource_docs", "release", "grant_permissions"):
            self.assertEqual(self.gateway[key], self.legacy[key])

    def test_package_validation_does_not_include_knowledgebase_imports(self):
        for space, generate_type in (("bkaidev", "space"), ("system-bkaidev", "global")):
            with self.subTest(generate_type=generate_type):
                initializer = BkaiInit(space=space, variables={"GENERATE_TYPE": generate_type})
                report = initializer.validate(ROOT / "ai-agent/bkai.yaml")
                self.assertTrue(report.events)
                self.assertNotIn("KnowledgeBase", {event.kind for event in report.events})
        # Omitting this field preserves existing bindings rather than sending an empty list.
        self.assertNotIn("knowledgebases", self.agent["spec"])

    def test_agent_selects_only_registered_read_only_tools(self):
        servers = {server["name"]: server for server in self.gateway["stages"][0]["mcp_servers"]}
        for binding in self.agent["spec"]["mcps"]:
            with self.subTest(mcp=binding["code"]):
                self.assertIs(binding["is_selected_all"], False)
                names = [tool["tool_name"] for tool in binding["selected_tools"]]
                # An empty selection may fall back to loading all tools in the runtime.
                self.assertTrue(names)
                self.assertEqual(len(names), len(set(names)))
                self.assertTrue(all(name.startswith("get_") or name == "preview_task_tree" for name in names))
                server = servers[binding["code"].removeprefix("bk-sops-prod-")]
                self.assertLessEqual(set(names), set(server["resource_names"]))

    def test_gateway_retains_write_tools_for_other_clients(self):
        servers = {server["name"]: set(server["resource_names"]) for server in self.gateway["stages"][0]["mcp_servers"]}
        self.assertLessEqual(
            {"create_task", "start_task", "operate_task", "operate_node", "node_callback"}, servers["task"]
        )
        self.assertLessEqual(
            {
                "create_periodic_task",
                "modify_constants_for_periodic_task",
                "modify_cron_for_periodic_task",
                "set_periodic_task_enabled",
            },
            servers["periodic"],
        )

    def test_gateway_keeps_existing_backend_timeout(self):
        self.assertEqual(self.gateway["stages"][0]["backends"][0]["config"]["timeout"], 120)
