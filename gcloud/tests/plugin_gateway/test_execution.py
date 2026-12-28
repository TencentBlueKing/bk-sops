import os
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.utils import timezone

from gcloud.core.models import Project
from gcloud.plugin_gateway.exceptions import (
    PluginGatewayConflictError,
    PluginGatewayContextResolveError,
    PluginGatewayPluginNotEnabledError,
)
from gcloud.plugin_gateway.models import PluginGatewayRun, PluginGatewaySourceConfig
from gcloud.plugin_gateway.services.execution import PluginGatewayExecutionService
from gcloud.plugin_gateway.tasks import sweep_expired_plugin_gateway_runs
from gcloud.utils import crypto


@override_settings(PLUGIN_GATEWAY_ENABLE=True)
class PluginGatewayExecutionServiceTestCase(TestCase):
    def setUp(self):
        self.source_config = PluginGatewaySourceConfig.objects.create(
            source_key="bkflow",
            display_name="BKFlow",
            default_project_id=2001,
            callback_domain_allow_list=["bkflow.example.com"],
            allowed_app_codes=["bkflow-app", "job-app"],
            is_enabled=True,
        )
        self.payload = {
            "source_key": "bkflow",
            "plugin_id": "plugin_job_execute",
            "plugin_version": "1.2.0",
            "client_request_id": "task_1_node_1_attempt_1",
            "callback_url": "https://bkflow.example.com/callback",
            "callback_token": "token-001",
            "inputs": {"biz_id": 2},
        }
        self.get_plugin_reference_patcher = patch(
            "gcloud.plugin_gateway.services.execution.PluginGatewayCatalogService.get_plugin_reference",
            side_effect=self._get_plugin_reference,
        )
        self.get_plugin_reference_patcher.start()
        self.addCleanup(self.get_plugin_reference_patcher.stop)
        self.dispatch_apply_async_patcher = patch(
            "gcloud.plugin_gateway.services.execution.dispatch_plugin_gateway_run.apply_async"
        )
        self.mock_dispatch_apply_async = self.dispatch_apply_async_patcher.start()
        self.addCleanup(self.dispatch_apply_async_patcher.stop)

    def _get_plugin_reference(self, plugin_id):
        return {
            "id": plugin_id,
            "plugin_code": plugin_id,
            "plugin_source": "third_party",
            "versions": ["1.2.0"],
        }

    def _create_run(self, **overrides):
        defaults = {
            "source_key": "bkflow",
            "plugin_id": "plugin_job_execute",
            "plugin_version": "1.2.0",
            "client_request_id": "task_1_node_1_attempt_1",
            "open_plugin_run_id": "4f3c2b1a0d9e8f7766554433221100aa",
            "callback_url": "https://bkflow.example.com/callback",
            "callback_token": crypto.encrypt("token-001"),
            "run_status": PluginGatewayRun.Status.WAITING_CALLBACK,
            "caller_app_code": "bkflow-app",
            "trigger_payload": {"project_id": 2001},
        }
        defaults.update(overrides)
        return PluginGatewayRun.objects.create(**defaults)

    def test_create_run_scopes_idempotency_by_caller_app_code(self):
        first_run, first_created = PluginGatewayExecutionService.create_run("bkflow-app", self.payload)
        second_run, second_created = PluginGatewayExecutionService.create_run("job-app", self.payload)

        self.assertTrue(first_created)
        self.assertTrue(second_created)
        self.assertNotEqual(first_run.pk, second_run.pk)
        self.assertEqual(
            PluginGatewayRun.objects.filter(client_request_id=self.payload["client_request_id"]).count(), 2
        )

    def test_create_run_encrypts_callback_token(self):
        run, created = PluginGatewayExecutionService.create_run("bkflow-app", self.payload)

        self.assertTrue(created)
        self.assertNotEqual(run.callback_token, self.payload["callback_token"])
        self.assertEqual(crypto.decrypt(run.callback_token), self.payload["callback_token"])

    def test_create_run_persists_context_and_created_state(self):
        payload = dict(self.payload)
        payload["context"] = {"scope_type": "biz", "scope_value": "2", "operator": "zhangsan"}

        run, created = PluginGatewayExecutionService.create_run("bkflow-app", payload)

        self.assertTrue(created)
        self.assertEqual(run.run_status, PluginGatewayRun.Status.CREATED)
        self.assertEqual(run.trigger_payload["context"]["operator"], "zhangsan")
        self.assertIsNotNone(run.execution_expire_at)

    def test_create_run_rejects_do_not_open_plugin(self):
        self.source_config.do_not_open_list = ["plugin_job_execute"]
        self.source_config.save()

        with self.assertRaises(PluginGatewayPluginNotEnabledError):
            PluginGatewayExecutionService.create_run("bkflow-app", self.payload)

    def test_create_run_rejects_idempotent_conflict_for_same_app(self):
        PluginGatewayExecutionService.create_run("bkflow-app", self.payload)

        conflict_payload = dict(self.payload)
        conflict_payload["plugin_id"] = "plugin_job_status"

        with self.assertRaises(PluginGatewayConflictError):
            PluginGatewayExecutionService.create_run("bkflow-app", conflict_payload)

    def test_create_run_rejects_idempotent_conflict_on_token_only(self):
        PluginGatewayExecutionService.create_run("bkflow-app", self.payload)

        conflict_payload = dict(self.payload)
        conflict_payload["callback_token"] = "token-different"

        with self.assertRaisesRegex(PluginGatewayConflictError, "callback_token"):
            PluginGatewayExecutionService.create_run("bkflow-app", conflict_payload)

    def test_create_run_handles_integrity_error_as_idempotent(self):
        """并发场景下两条请求同时进入 created=True，其中之一被唯一约束拦截，
        应该被转换为幂等复用而不是 500。"""

        first_run, _ = PluginGatewayExecutionService.create_run("bkflow-app", self.payload)

        def _racy_get_or_create(*args, **kwargs):
            # 模拟另一条请求已抢先写入后本次 get_or_create 命中唯一约束
            raise IntegrityError("duplicate key")

        with patch.object(PluginGatewayRun.objects, "get_or_create", side_effect=_racy_get_or_create):
            run, created = PluginGatewayExecutionService.create_run("bkflow-app", self.payload)

        self.assertFalse(created)
        self.assertEqual(run.pk, first_run.pk)

    def test_create_run_fast_path_does_not_decrypt_token_on_clear_conflict(self):
        """当非 token 字段已经不一致时，不应再为比对 token 付出解密成本。"""

        PluginGatewayExecutionService.create_run("bkflow-app", self.payload)

        conflict_payload = dict(self.payload)
        conflict_payload["plugin_id"] = "plugin_job_status"

        with patch("gcloud.plugin_gateway.services.execution.crypto.decrypt") as mock_decrypt:
            with self.assertRaises(PluginGatewayConflictError):
                PluginGatewayExecutionService.create_run("bkflow-app", conflict_payload)

        mock_decrypt.assert_not_called()

    def test_create_run_dispatches_async_runtime_once_created(self):
        run, created = PluginGatewayExecutionService.create_run("bkflow-app", self.payload)

        self.assertTrue(created)
        self.mock_dispatch_apply_async.assert_called_once_with(kwargs={"open_plugin_run_id": run.open_plugin_run_id})

    @patch("gcloud.plugin_gateway.services.execution.PluginGatewayCallbackService.callback_run")
    def test_cancel_run_updates_status_and_triggers_callback(self, mock_callback_run):
        run = self._create_run()

        result = PluginGatewayExecutionService.cancel_run(run.open_plugin_run_id, "bkflow-app")

        run.refresh_from_db()
        self.assertEqual(result.run_status, PluginGatewayRun.Status.CANCELLED)
        self.assertEqual(run.run_status, PluginGatewayRun.Status.CANCELLED)
        self.assertEqual(run.error_message, "run cancelled by caller")
        mock_callback_run.assert_called_once_with(
            open_plugin_run_id=run.open_plugin_run_id,
            run_status=PluginGatewayRun.Status.CANCELLED,
            outputs={},
            error_message="run cancelled by caller",
        )

    @patch("gcloud.plugin_gateway.tasks.PluginGatewayCallbackService.callback_run")
    def test_sweep_marks_expired_running_failed(self, mock_callback_run):
        run = self._create_run(
            run_status=PluginGatewayRun.Status.RUNNING,
            execution_expire_at=timezone.now() - timedelta(seconds=1),
        )

        sweep_expired_plugin_gateway_runs()

        mock_callback_run.assert_called_once_with(
            open_plugin_run_id=run.open_plugin_run_id,
            run_status=PluginGatewayRun.Status.FAILED,
            error_message="execution timeout",
        )

    @patch("gcloud.plugin_gateway.services.execution.PluginGatewayCallbackService.callback_run")
    def test_cancel_already_terminal_is_idempotent(self, mock_callback_run):
        run = self._create_run(run_status=PluginGatewayRun.Status.SUCCEEDED)

        result = PluginGatewayExecutionService.cancel_run(run.open_plugin_run_id, "bkflow-app")

        self.assertEqual(result.run_status, PluginGatewayRun.Status.SUCCEEDED)
        mock_callback_run.assert_not_called()

    @patch("gcloud.plugin_gateway.services.execution.PluginGatewayCallbackService.callback_run")
    def test_cancel_underlying_failure_still_marks_cancelled(self, mock_callback_run):
        run = self._create_run()

        with patch.object(
            PluginGatewayExecutionService,
            "_cancel_underlying_best_effort",
            side_effect=RuntimeError("boom"),
        ):
            result = PluginGatewayExecutionService.cancel_run(run.open_plugin_run_id, "bkflow-app")

        run.refresh_from_db()
        self.assertEqual(result.run_status, PluginGatewayRun.Status.CANCELLED)
        self.assertEqual(run.run_status, PluginGatewayRun.Status.CANCELLED)
        mock_callback_run.assert_called_once()

    def test_create_run_rejects_unlisted_caller_app_code(self):
        with self.assertRaises(PermissionError):
            PluginGatewayExecutionService.create_run("other-app", self.payload)

    def test_create_run_rejects_unbound_source_by_default_and_allows_with_env_flag(self):
        self.source_config.allowed_app_codes = []
        self.source_config.save(update_fields=["allowed_app_codes"])

        with patch.dict(os.environ, {"PLUGIN_GATEWAY_ALLOW_UNBOUND_SOURCE_APPS": ""}):
            with self.assertRaises(PermissionError):
                PluginGatewayExecutionService.create_run("bkflow-app", self.payload)

        with patch.dict(os.environ, {"PLUGIN_GATEWAY_ALLOW_UNBOUND_SOURCE_APPS": "true"}):
            run, created = PluginGatewayExecutionService.create_run("bkflow-app", self.payload)
            self.assertTrue(created)
            self.assertEqual(run.caller_app_code, "bkflow-app")

    @override_settings(BK_IAM_SKIP=False)
    @patch("gcloud.plugin_gateway.services.execution.get_iam_client")
    def test_create_run_enforces_project_view_iam_and_tenant_match(self, mock_get_iam_client):
        project = Project.objects.create(
            name="tenant_a_proj", creator="admin", bk_biz_id=301, from_cmdb=True, tenant_id="tenant-a"
        )
        self.source_config.default_project_id = project.id
        self.source_config.save(update_fields=["default_project_id"])

        payload = dict(self.payload)
        payload["operator"] = "alice"
        payload["tenant_id"] = "tenant-a"
        payload["context"] = {"scope_type": "biz", "scope_value": "301", "operator": "alice"}

        mock_iam = MagicMock()
        mock_iam.is_allowed.return_value = False
        mock_get_iam_client.return_value = mock_iam

        with self.assertRaises(PermissionError):
            PluginGatewayExecutionService.create_run("bkflow-app", payload)

        mock_iam.is_allowed.return_value = True
        run, created = PluginGatewayExecutionService.create_run("bkflow-app", payload)
        self.assertTrue(created)
        self.assertEqual(run.trigger_payload["tenant_id"], "tenant-a")

        other_tenant_payload = dict(payload)
        other_tenant_payload["client_request_id"] = "req-tenant-b"
        other_tenant_payload["tenant_id"] = "tenant-b"
        with self.assertRaises(PluginGatewayContextResolveError):
            PluginGatewayExecutionService.create_run("bkflow-app", other_tenant_payload)
