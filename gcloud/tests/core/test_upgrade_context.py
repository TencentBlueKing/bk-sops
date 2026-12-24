from unittest.mock import Mock, patch

from bamboo_engine.context import Context
from bamboo_engine.eri import ContextValue, ContextValueType, ExecutionData
from django.test import TestCase, override_settings
from pipeline.eri.imp.service import ServiceWrapper
from pipeline.eri.runtime import BambooDjangoRuntime

from pipeline_plugins.components.collections.sites.open.job.all_biz_fast_execute_script.base_service import JobService
from pipeline_plugins.components.collections.sites.open.job.all_biz_fast_execute_script.v1_1 import (
    AllBizJobFastExecuteScriptService,
)
from pipeline_plugins.variables.collections.common import StaffGroupSelector


class UpgradeContextTest(TestCase):
    def setUp(self):
        # 7.2 已经启动、在审批或外部回调处等待的任务，根输入没有 tenant_id。
        self.inputs = {"project_id": 1, "task_id": 42, "executor": "alice", "biz_cc_id": 22}
        self.root = ExecutionData(inputs=self.inputs, outputs={})
        self.data = ExecutionData(inputs={"all_biz_cc_id": 22, "__executor_proxy": "proxy"}, outputs={})

    def resolve_staff(self):
        staff = ContextValue(
            key="${staff}", type=ContextValueType.COMPUTE, value=["bk_biz_maintainer"], code=StaffGroupSelector.code
        )
        return Context(BambooDjangoRuntime(), [staff], self.inputs).hydrate()

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    @patch("pipeline_plugins.variables.collections.common.get_notify_receivers")
    def test_legacy_variable_is_resolved_before_service_execution(self, notify):
        notify.return_value = {"result": True, "data": "bob"}
        self.assertEqual(self.resolve_staff(), {"${staff}": "bob"})
        self.assertEqual(notify.call_args.args[:3], ("default", "alice", 22))
        self.assertNotIn("tenant_id", self.inputs)

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    @patch.object(JobService, "schedule", return_value=True)
    @patch(
        "pipeline_plugins.components.collections.sites.open.job.all_biz_fast_execute_script.base_service.has_biz_set"
    )
    def test_legacy_job_schedule_and_retry(self, has_biz_set, schedule):
        wrapper = ServiceWrapper(AllBizJobFastExecuteScriptService())
        self.assertTrue(wrapper.schedule(None, self.data, self.root))
        has_biz_set.assert_called_once_with("default", 22)
        self.assertEqual(schedule.call_args.args[1].inputs.tenant_id, "default")
        service = Mock()
        wrapper = ServiceWrapper(service)
        for _ in range(2):
            wrapper.execute(self.data, self.root)
            inputs = service.execute.call_args.args[1].inputs
            self.assertEqual((inputs.tenant_id, inputs.executor), ("default", "proxy"))
        self.assertNotIn("tenant_id", self.root.inputs)

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    def test_multi_tenant_missing_tenant_stops_before_execution(self):
        service = Mock()
        wrapper = ServiceWrapper(service)
        with self.assertRaises(ValueError):
            self.resolve_staff()
        with self.assertRaises(ValueError):
            wrapper.execute(self.data, self.root)
        with self.assertRaises(ValueError):
            wrapper.schedule(None, self.data, self.root)
        self.assertFalse(service.mock_calls)

    @patch("pipeline_plugins.variables.collections.common.get_notify_receivers")
    def test_new_inputs_preserve_explicit_tenant(self, notify):
        notify.return_value = {"result": True, "data": "bob"}
        self.inputs["tenant_id"] = "tenant-a"
        for multi in (False, True):
            with self.settings(ENABLE_MULTI_TENANT_MODE=multi):
                self.resolve_staff()
                self.assertEqual(notify.call_args.args[0], "tenant-a")
                service = Mock()
                ServiceWrapper(service).execute(self.data, ExecutionData(inputs=self.inputs, outputs={}))
                self.assertEqual(service.execute.call_args.args[1].inputs.tenant_id, "tenant-a")
