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

import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml
from blue_krill.encrypt.handler import EncryptHandler
from blueapps.contrib.encrypt import CIPHER_PREFIX
from cryptography.fernet import Fernet
from django.core.management.base import CommandError
from django.test import override_settings

from gcloud.apigw import apps as apigw_apps
from gcloud.apigw.management.commands import sync_saas_apigw


class SyncSaasApigwTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(override_settings(SYNC_APIGW_MCP_SERVERS=True))
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self.command = sync_saas_apigw.Command(stdout=self.stdout, stderr=self.stderr)
        self.paas = patch.object(sync_saas_apigw.env, "IS_PAAS_V3", True)
        self.paas.start()
        self.addCleanup(self.paas.stop)
        self.output = redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    @patch.object(sync_saas_apigw, "call_command")
    def test_success_runs_resource_docs_release_and_permissions(self, call_command):
        self.command.handle()
        self.assertEqual(
            [call.args[0] for call in call_command.call_args_list],
            [
                "sync_apigw_config",
                "sync_apigw_stage",
                "sync_apigw_resources",
                "sync_resource_docs_by_archive",
                "create_version_and_release_apigw",
                "grant_apigw_permissions",
                "sync_apigw_stage_mcp_servers",
                "fetch_apigw_public_key",
            ],
        )
        self.assertEqual(self.stderr.getvalue(), "")

    @patch.object(sync_saas_apigw, "call_command")
    def test_release_targets_only_the_current_gateway_stage(self, call_command):
        for environment, stage in (("stag", "stage"), ("prod", "prod"), ("dev", "dev")):
            with self.subTest(environment=environment), override_settings(
                ENVIRONMENT=environment, BK_APIGW_STAGE_NAME=stage
            ):
                call_command.reset_mock()
                self.command.handle()
                releases = [c for c in call_command.call_args_list if c.args[0] == "create_version_and_release_apigw"]
                self.assertEqual([c.kwargs.get("stage") for c in releases], [[stage]])

    @patch.object(sync_saas_apigw, "call_command")
    def test_invalid_stage_stops_before_any_gateway_changes(self, call_command):
        invalid = [("stag", stage) for stage in (None, "", " ", "prod", ["stage", "prod"])]
        for environment, stage in invalid + [("prod", "stage"), ("unknown", "prod")]:
            with self.subTest(environment=environment, stage=stage), override_settings(
                ENVIRONMENT=environment, BK_APIGW_STAGE_NAME=stage
            ):
                with self.assertRaisesRegex(CommandError, "BK_APIGW_STAGE_NAME"):
                    self.command.handle()
                call_command.assert_not_called()

    @patch.object(sync_saas_apigw, "call_command")
    def test_non_paas_v3_does_not_sync(self, call_command):
        with patch.object(sync_saas_apigw.env, "IS_PAAS_V3", False):
            self.command.handle()
        call_command.assert_not_called()

    def test_resource_failure_preserves_error_and_stops_release(self):
        for error in (SystemExit(1), CommandError("duplicate operationId"), RuntimeError("sync failed")):
            with self.subTest(error=type(error).__name__):
                self.stderr.seek(0)
                self.stderr.truncate()
                with patch.object(sync_saas_apigw, "call_command", side_effect=[None, None, error]) as call_command:
                    with self.assertRaises(type(error)) as raised:
                        self.command.handle()
                self.assertIs(raised.exception, error)
                self.assertEqual(call_command.call_count, 3)
                self.assertIn("apigw_log_resource_migration.md", self.stderr.getvalue())
                self.assertIn("后续文档同步和版本发布未执行", self.stderr.getvalue())

    @patch.object(sync_saas_apigw, "call_command", side_effect=[None, None, SystemExit(0)])
    def test_successful_exit_does_not_print_failure(self, call_command):
        with self.assertRaises(SystemExit) as raised:
            self.command.handle()
        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(self.stderr.getvalue(), "")

    @override_settings(SYNC_APIGW_MCP_SERVERS=False)
    @patch.object(sync_saas_apigw, "call_command")
    def test_legacy_gateway_still_releases_and_fetches_public_key(self, call_command):
        self.command.handle()
        commands = [call.args[0] for call in call_command.call_args_list]
        self.assertNotIn("sync_apigw_stage_mcp_servers", commands)
        self.assertEqual(
            commands[-3:], ["create_version_and_release_apigw", "grant_apigw_permissions", "fetch_apigw_public_key"]
        )

    @patch("gcloud.conf.settings.ESB_GET_CLIENT_BY_USER")
    def test_application_startup_does_not_fetch_esb_public_key(self, esb_client):
        config = apigw_apps.ApiConfig("gcloud.apigw", apigw_apps)
        for is_paas_v3 in (False, True):
            with self.subTest(is_paas_v3=is_paas_v3), patch.object(sync_saas_apigw.env, "IS_PAAS_V3", is_paas_v3):
                config.ready()
        esb_client.assert_not_called()

    def test_backend_path_parameters_are_captured_by_the_gateway(self):
        path = Path(sync_saas_apigw.__file__).parent / "data/api-resources.yml"
        for route, methods in yaml.safe_load(path.read_text())["paths"].items():
            params = set(re.findall(r"{(\w+)}", route))
            for operation in methods.values():
                backend = operation["x-bk-apigateway-resource"]["backend"]["path"]
                with self.subTest(operation=operation["operationId"]):
                    self.assertLessEqual(set(re.findall(r"{(\w+)}", backend)), params)

    def test_required_gateway_key_failure_still_stops_sync(self):
        for error in (SystemExit(1), CommandError("public key missing"), RuntimeError("request failed")):
            with self.subTest(error=type(error).__name__):
                with patch.object(sync_saas_apigw, "call_command", side_effect=[None] * 7 + [error]) as call_command:
                    with self.assertRaises(type(error)) as raised:
                        self.command.handle()
                self.assertIs(raised.exception, error)
                self.assertEqual(call_command.call_args.args[0], "fetch_apigw_public_key")
                self.assertEqual(call_command.call_count, 8)


class AppSecretTest(unittest.TestCase):
    def test_legacy_secret_is_decrypted_before_config_captures_iam_credentials(self):
        secret = Fernet.generate_key()
        handler = EncryptHandler(encrypt_cipher_type="FernetCipher", secret_key=secret)
        for name in ("APP_TOKEN", "BKPAAS_APP_SECRET"):
            with self.subTest(name=name):
                # 使用新进程，防止测试进程已缓存的 config 掩盖首次导入时的读取顺序。
                result = subprocess.run(
                    [sys.executable, "-c", "import config; assert config.SECRET_KEY == 'test-secret'"],
                    cwd=Path(__file__).resolve().parents[3],
                    env={
                        "PATH": os.environ["PATH"],
                        "BKPAAS_ENCRYPT_SECRET_KEY": secret.decode(),
                        "BKPAAS_ENCRYPTED_ENV_KEYS": name,
                        name: CIPHER_PREFIX + handler.encrypt("test-secret"),
                    },
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


class PreReleaseTest(unittest.TestCase):
    # 仅用于测试的合法 Fernet 密钥：44 位 URL-safe Base64，解码后 32 字节
    callback_key = "A" * 43 + "="
    commands = [
        "migrate",
        "createcachetable",
        "update_component_models",
        "update_variable_models",
        "sync_saas_apigw",
        "ensure_iam_v4_model",
        "register_bksops_notice",
        "sync_webhook_events",
        "sync_agent",
        "init_tenant",
    ]

    def run_pre_release(self, fail_command="", callback_key=callback_key, kms_key=None, extra_env=None):
        # Replace python so no real migration, gateway or notification can run.
        # 密钥检查通过 `python -` 执行，交给真实解释器运行，确保测的是脚本里的检查逻辑。
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            python = root / "python"
            python.write_text(
                "#!/bin/bash\n"
                'if [ "$1" = "-" ]; then exec "$TEST_REAL_PYTHON" -; fi\n'
                'printf "%s\\n" "$2" >> "$TEST_COMMAND_LOG"\n'
                'if [ "$2" = "$TEST_FAIL_COMMAND" ]; then exit 23; fi\n'
            )
            python.chmod(0o755)
            log = root / "commands.log"
            env = {
                "PATH": directory + os.pathsep + os.defpath,
                "TEST_COMMAND_LOG": str(log),
                "TEST_FAIL_COMMAND": fail_command,
                "TEST_REAL_PYTHON": sys.executable,
            }
            if callback_key is not None:
                env["BKAPP_CALLBACK_KEY"] = callback_key
            if extra_env:
                env.update(extra_env)
            if kms_key is not None:
                decrypt_module = root / "blueapps" / "contrib" / "encrypt.py"
                decrypt_module.parent.mkdir(parents=True)
                (root / "blueapps" / "__init__.py").touch()
                (decrypt_module.parent / "__init__.py").touch()
                decrypt_module.write_text(
                    "import os\n"
                    "def decrypt_encrypted_environment():\n"
                    '    os.environ["BKAPP_CALLBACK_KEY"] = os.environ["TEST_KMS_CALLBACK_KEY"]\n'
                )
                env.update(BKPAAS_KMS_ENABLED="true", TEST_KMS_CALLBACK_KEY=kms_key)
            result = subprocess.run(
                ["/bin/bash", str(Path(__file__).resolve().parents[3] / "bin/pre_release")],
                cwd=directory,
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            commands = log.read_text().splitlines() if log.exists() else []
            return result.returncode, commands, result.stderr

    def test_success_runs_all_initialization_steps(self):
        code, commands, _stderr = self.run_pre_release()
        self.assertEqual(code, 0)
        self.assertEqual(commands, self.commands)

    def test_failure_stops_at_failed_step_and_preserves_exit_code(self):
        for index, command in enumerate(self.commands):
            with self.subTest(command=command):
                code, commands, _stderr = self.run_pre_release(command)
                self.assertEqual(code, 23)
                self.assertEqual(commands, self.commands[: index + 1])

    def test_legacy_encrypted_callback_key_is_decrypted_before_check(self):
        secret = Fernet.generate_key()
        handler = EncryptHandler(encrypt_cipher_type="FernetCipher", secret_key=secret)
        code, commands, stderr = self.run_pre_release(
            callback_key=CIPHER_PREFIX + handler.encrypt(self.callback_key),
            extra_env={
                "BKPAAS_ENCRYPT_SECRET_KEY": secret.decode(),
                "BKPAAS_ENCRYPTED_ENV_KEYS": "BKAPP_CALLBACK_KEY",
            },
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(commands, self.commands)

    def test_kms_callback_key_is_decrypted_before_check(self):
        code, commands, _stderr = self.run_pre_release(callback_key=None, kms_key=self.callback_key)
        self.assertEqual(code, 0)
        self.assertEqual(commands, self.commands)

    def test_invalid_decrypted_callback_key_stops_before_migrate(self):
        code, commands, stderr = self.run_pre_release(callback_key=None, kms_key="invalid")
        self.assertEqual(code, 1)
        self.assertEqual(commands, [])
        self.assertIn("32", stderr)

    def test_missing_callback_key_stops_before_migrate(self):
        code, commands, stderr = self.run_pre_release(callback_key=None)
        self.assertEqual(code, 1)
        self.assertEqual(commands, [])
        self.assertIn("BKAPP_CALLBACK_KEY", stderr)
        self.assertIn("核对原密钥", stderr)
        self.assertIn("Fernet.generate_key()", stderr)

    def test_invalid_callback_key_stops_before_migrate(self):
        code, commands, stderr = self.run_pre_release(callback_key="not-a-fernet-key")
        self.assertEqual(code, 1)
        self.assertEqual(commands, [])
        self.assertIn("32", stderr)
        self.assertIn("核对原密钥", stderr)
        self.assertNotIn("not-a-fernet-key", stderr)
