# -*- coding: utf-8 -*-

import json
from unittest.mock import patch

from django.test import TestCase, override_settings

from gcloud.plugin_gateway.constants import (
    PLUGIN_SOURCE_BUILTIN,
    PLUGIN_SOURCE_THIRD_PARTY,
    UNIFORM_API_WRAPPER_VERSION,
    decode_plugin_id,
    encode_plugin_id,
)
from gcloud.plugin_gateway.services.builtin_catalog import BuiltinCatalogService
from pipeline_plugins.components.collections.http.v1_0 import HttpComponent
from pipeline_plugins.components.collections.sites.open.bk.approve.v1_0 import ApproveService
from pipeline_plugins.components.collections.sites.open.cc.batch_transfer_host_module.v1_1 import (
    CCBatchTransferHostModule,
)
from pipeline_plugins.components.collections.sites.open.job.execute_task.v2_0 import JobExecuteTaskComponent
from pipeline_plugins.components.collections.sites.open.job.fast_execute_script.v2_0 import (
    JobFastExecuteScriptComponent,
)


class TestBuiltinOutputs(TestCase):
    def test_approval_ticket_id(self):
        outputs = {field.key: field for field in ApproveService().outputs_format()}
        self.assertEqual(outputs["id"].schema.as_dict()["type"], "int")

    def test_host_transfer_uses_runtime_keys_and_array_items(self):
        schemas = {field.key: field.schema.as_dict() for field in CCBatchTransferHostModule().outputs_format()}
        self.assertEqual(set(schemas), {"transfer_host_module_success", "transfer_host_module_failed"})
        row = schemas["transfer_host_module_success"]["items"]
        self.assertTrue(row["properties"]["cc_transfer_host_ip"]["description"])
        self.assertEqual(schemas["transfer_host_module_failed"]["items"]["type"], "string")

    def test_monitor_and_nodeman_output_variants(self):
        from pipeline_plugins.components.collections.sites.open.monitor.alarm_shield_disable.v1_0 import (
            MonitorAlarmShieldDisableService,
        )
        from pipeline_plugins.components.collections.sites.open.nodeman.plugin_operate.v2_0 import (
            NodemanPluginOperateService,
        )

        monitor = {field.key: field.schema.as_dict() for field in MonitorAlarmShieldDisableService().outputs_format()}
        self.assertEqual(monitor["data"]["type"], "object")
        result = monitor["data"]["properties"]["result"]
        self.assertEqual(result["type"], ["object", "string"])
        self.assertTrue(result["properties"]["id"]["description"])
        nodeman = {field.key: field.as_dict() for field in NodemanPluginOperateService().outputs_format()}
        self.assertEqual(nodeman["job_id"]["type"], "int")
        self.assertEqual(nodeman["job_id"]["schema"]["type"], ["integer", "string"])
        self.assertEqual(nodeman["job_url"]["schema"]["type"], ["string", "array"])
        self.assertEqual(nodeman["job_url"]["schema"]["items"]["type"], "string")

    def test_job_batch_outputs_follow_version(self):
        from pipeline_plugins.components.collections.sites.open.job.fast_push_file.v2_0 import (
            JobFastPushFileService as PushV2,
        )
        from pipeline_plugins.components.collections.sites.open.job.fast_push_file.v3_1 import (
            JobFastPushFileService as PushV31,
        )

        for service in (PushV2(), PushV31()):
            schemas = {field.key: field.schema.as_dict() for field in service.outputs_format()}
            self.assertEqual(schemas["task_count"]["type"], "int")
            self.assertEqual(schemas["job_instance_id_list"]["items"]["type"], "int")
            self.assertEqual(schemas["job_inst_url"]["items"]["type"], "string")
            self.assertEqual("failure_inst_url" in schemas, isinstance(service, PushV31))


class TestPluginIdCodec(TestCase):
    def test_encode_builtin(self):
        self.assertEqual(encode_plugin_id(PLUGIN_SOURCE_BUILTIN, "job_execute_task"), "builtin__job_execute_task")

    def test_decode_builtin(self):
        self.assertEqual(decode_plugin_id("builtin__job_execute_task"), (PLUGIN_SOURCE_BUILTIN, "job_execute_task"))

    def test_decode_legacy_third_party_is_bare_code(self):
        self.assertEqual(decode_plugin_id("bk_plugin_demo"), (PLUGIN_SOURCE_THIRD_PARTY, "bk_plugin_demo"))


class FakeService:
    def inputs_format(self):
        return []

    def outputs_format(self):
        return []


class FakeComponent:
    code = "job_execute_task"
    name = "执行作业"
    group_name = "JOB"
    version = "legacy"
    bound_service = FakeService


class FakeRemotePluginComponent(FakeComponent):
    code = "remote_plugin"
    name = "RemotePlugin"


class FakeSubprocessPluginComponent(FakeComponent):
    code = "subprocess_plugin"
    name = "SubprocessPlugin"


class TestBuiltinCatalog(TestCase):
    @patch("gcloud.plugin_gateway.services.builtin_catalog.ComponentLibrary")
    def test_list_builtin_plugins(self, mock_lib):
        mock_lib.component_list.return_value = [FakeComponent]
        mock_lib.get_component_class.return_value = FakeComponent

        plugins = BuiltinCatalogService.list_plugins()

        self.assertEqual(plugins[0]["plugin_source"], PLUGIN_SOURCE_BUILTIN)
        self.assertEqual(plugins[0]["id"], "builtin__job_execute_task")
        self.assertEqual(plugins[0]["plugin_code"], "job_execute_task")
        self.assertEqual(plugins[0]["category"], "JOB")
        self.assertEqual(plugins[0]["wrapper_version"], UNIFORM_API_WRAPPER_VERSION)
        self.assertIn("legacy", plugins[0]["versions"])

    @patch("gcloud.plugin_gateway.services.builtin_catalog.ComponentLibrary")
    def test_list_builtin_plugins_excludes_gateway_shell_components(self, mock_lib):
        mock_lib.component_list.return_value = [
            FakeComponent,
            FakeRemotePluginComponent,
            FakeSubprocessPluginComponent,
        ]

        plugins = BuiltinCatalogService.list_plugins()

        self.assertEqual([plugin["plugin_code"] for plugin in plugins], ["job_execute_task"])

    @patch("gcloud.plugin_gateway.services.builtin_catalog.ComponentLibrary")
    def test_http_detail_exposes_runtime_timeout_input(self, mock_lib):
        mock_lib.get_component_class.return_value = HttpComponent

        detail = BuiltinCatalogService.get_plugin_detail("bk_http_request", "v1.0")

        input_keys = [item["key"] for item in detail["inputs"]]
        self.assertIn("bk_http_timeout", input_keys)
        self.assertNotIn("bk_http_request_timeout", input_keys)

        fields = {item["key"]: item for item in detail["inputs"]}
        self.assertEqual(fields["bk_http_timeout"]["type"], "int")
        self.assertEqual(fields["bk_http_request_header"]["type"], "list")
        self.assertEqual(fields["bk_http_request_header"]["form_type"], "table")
        self.assertEqual(
            [item["key"] for item in fields["bk_http_request_header"]["table"]["fields"]],
            ["name", "value"],
        )

    @patch("gcloud.plugin_gateway.services.builtin_catalog.ComponentLibrary")
    @override_settings(BK_SOPS_HOST="https://bksops.example.com/")
    def test_builtin_detail_exposes_declarative_form_schema(self, mock_lib):
        mock_lib.get_component_class.return_value = JobFastExecuteScriptComponent

        detail = BuiltinCatalogService.get_plugin_detail("job_fast_execute_script", "v2.0")

        self.assertEqual(detail["forms"]["input"]["type"], "component_js")
        self.assertEqual(detail["forms"]["input"]["key"], "job_fast_execute_script")
        self.assertTrue(detail["forms"]["input"]["data"].startswith("https://bksops.example.com/"))
        self.assertIsNone(detail["forms"]["output"])
        self.assertEqual(
            detail["form_schema"]["properties"]["job_content"]["ui:component"]["name"],
            "codeEditor",
        )
        json.dumps(detail["form_schema"])
        outputs = {field["key"]: field for field in detail["outputs"]}
        self.assertEqual(outputs["job_inst_name"]["schema"]["type"], "string")
        groups = outputs["job_tagged_ip_dict"]["schema"]["properties"]["value"]["properties"]
        self.assertTrue(groups["SUCCESS"]["properties"]["TAGS"]["properties"]["ALL"]["description"])
        self.assertIn("desc", groups["OTHER_FAILED"]["properties"])
        logs = outputs["log_outputs"]
        self.assertEqual(logs["type"], "json")
        self.assertEqual(logs["schema"]["type"], "object")
        self.assertEqual(logs["schema"]["description"], logs["description"])
        self.assertEqual(logs["schema"]["properties"], {})
        self.assertEqual(logs["schema"]["additionalProperties"]["type"], "string")
        self.assertTrue(logs["schema"]["additionalProperties"]["description"])
        self.assertEqual(detail["output_schema"]["properties"]["log_outputs"], logs["schema"])
        json.dumps(detail["output_schema"])

    @patch("gcloud.plugin_gateway.services.builtin_catalog.ComponentLibrary")
    @override_settings(BK_SOPS_HOST="https://bksops.example.com/")
    def test_job_execute_task_detail_exposes_native_input_and_output_forms(self, mock_lib):
        mock_lib.get_component_class.return_value = JobExecuteTaskComponent

        detail = BuiltinCatalogService.get_plugin_detail("job_execute_task", "2.0")

        self.assertEqual(
            detail["forms"],
            {
                "input": {
                    "type": "component_js",
                    "key": "job_execute_task",
                    "data": "https://bksops.example.com/static/components/atoms/job/execute_task/v2_0.js",
                    "is_embedded": False,
                    "base": None,
                },
                "output": {
                    "type": "component_js",
                    "key": "job_execute_task",
                    "data": "https://bksops.example.com/static/components/atoms/job/job_execute_task_output.js",
                    "is_embedded": False,
                    "base": None,
                },
            },
        )

    @patch("gcloud.plugin_gateway.services.builtin_catalog.ComponentLibrary")
    @patch.object(FakeService, "outputs_format")
    def test_builtin_output_without_schema_keeps_description(self, outputs_format, mock_lib):
        """没有 schema 的旧输出仍保留顶层说明。"""
        mock_lib.get_component_class.return_value = FakeComponent
        outputs_format.return_value = [{"name": "ID", "key": "id", "type": "string", "desc": "实例标识"}]
        detail = BuiltinCatalogService.get_plugin_detail("job_execute_task", "legacy")
        self.assertEqual(detail["outputs"][0]["description"], "实例标识")
        self.assertEqual(detail["outputs"][0]["desc"], "实例标识")
        self.assertEqual(detail["output_schema"]["properties"]["id"], {})
