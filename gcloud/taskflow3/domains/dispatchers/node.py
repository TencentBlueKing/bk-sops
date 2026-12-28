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

import logging
from copy import deepcopy
from typing import List, Optional

from bamboo_engine import api as bamboo_engine_api
from bamboo_engine import exceptions as bamboo_exceptions
from bamboo_engine import states as bamboo_engine_states
from bamboo_engine.engine import Engine
from bamboo_engine.eri import ContextValueType, NodeType, ScheduleType
from django.core.cache import cache
from django.db import InterfaceError, OperationalError
from django.utils.translation import gettext_lazy as _
from pipeline.component_framework.library import ComponentLibrary
from pipeline.engine import api as pipeline_api
from pipeline.engine import exceptions as pipeline_exceptions
from pipeline.engine import models as pipeline_engine_models
from pipeline.engine import states as pipeline_states
from pipeline.eri.models import CallbackData, Schedule
from pipeline.eri.runtime import BambooDjangoRuntime
from pipeline.log.models import LogEntry
from pipeline.models import PipelineInstance
from pipeline.parser.context import get_pipeline_context
from pipeline.service import task_service

from engine_pickle_obj.context import SystemObject
from gcloud import err_code
from gcloud.core.models import EngineConfig
from gcloud.core.trace import start_trace
from gcloud.project_constants.domains.context import get_project_constants_context
from gcloud.taskflow3.utils import format_pipeline_status
from gcloud.tasktmpl3.domains.constants import preview_node_inputs
from gcloud.utils.handlers import handle_plain_log
from pipeline_web.parser import WebPipelineAdapter
from pipeline_web.parser.format import format_web_data_to_pipeline_for_node

from .base import EngineCommandDispatcher, ensure_return_is_dict

logger = logging.getLogger("root")


class CallbackRuntime(BambooDjangoRuntime):
    write_started = False

    def set_callback_data(self, node_id, version, data):
        self.write_started = True
        return super().set_callback_data(node_id, version, data)


class SingleCallbackRuntime(CallbackRuntime):
    def set_callback_data(self, node_id, version, data):
        # 到达此处说明已通过引擎的进程、版本和调度校验。只为单回调拦截
        # HTTP 重发与后台补交的竞争；未取得派发回执时也不能盲目重发。
        schedule = self.get_schedule_with_node_and_version(node_id, version)
        if schedule.type != ScheduleType.CALLBACK:
            return super().set_callback_data(node_id, version, data)
        key = f"single_callback:{node_id}:{version}"
        if not cache.add(key, "sending", timeout=86400):
            raise bamboo_exceptions.InvalidOperationError("callback already submitted, check original delivery")
        try:
            return super().set_callback_data(node_id, version, data)
        except Exception:
            # 写入异常可能发生在提交后。仅在确认没有回调行时释放占位。
            if not CallbackData.objects.filter(node_id=node_id, version=version).exists():
                cache.delete(key)
                self.write_started = False
            raise


class InvalidNodePath(KeyError):
    """节点或子流程不在指定的流程路径中。"""


def get_node_at_path(node_id: str, pipeline: dict, subprocess_stack: Optional[list] = None) -> dict:
    try:
        for subprocess_id in subprocess_stack or []:
            pipeline = pipeline["activities"][subprocess_id]["pipeline"]
        nodes = {
            pipeline["start_event"]["id"]: pipeline["start_event"],
            pipeline["end_event"]["id"]: pipeline["end_event"],
        }
        nodes.update(pipeline["activities"])
        nodes.update(pipeline["gateways"])
        return nodes[node_id]
    except (KeyError, TypeError) as exc:
        raise InvalidNodePath(node_id) from exc


def _missing_loop_history(loop):
    return {
        "result": False,
        "data": {},
        "message": _("未找到第 {} 次循环的节点执行记录").format(loop),
        "code": err_code.CONTENT_NOT_EXIST.code,
    }


class NodeCommandDispatcher(EngineCommandDispatcher):
    NODE_COMMANDS = {
        "retry",
        "skip",
        "callback",
        "skip_exg",
        "skip_cpg",
        "pause",
        "resume",
        "pause_subproc",
        "resume_subproc",
        "forced_fail",
        "retry_subprocess",
    }

    def __init__(self, engine_ver: int, node_id: str, taskflow_id: int = None):
        self.engine_ver = engine_ver
        self.node_id = node_id
        self.taskflow_id = taskflow_id

    def dispatch(self, command: str, operator: str, **kwargs) -> dict:
        if self.engine_ver not in self.VALID_ENGINE_VER:
            return self._unsupported_engine_ver_result()

        if command not in self.NODE_COMMANDS:
            return {"result": False, "message": "task command is invalid", "code": err_code.INVALID_OPERATION.code}

        if self.engine_ver == EngineConfig.ENGINE_VER_V2 and command in {"pause", "resume", "skip_cpg"}:
            error = self._validate_node_action(command, kwargs)
            if error:
                return {"result": False, "message": error, "code": err_code.REQUEST_PARAM_INVALID.code}

        with start_trace(
            span_name="node_operate",
            propagate=False,
            task_id=self.taskflow_id,
            node_id=self.node_id,
            engine_ver=self.engine_ver,
            node_command=command,
        ):
            return getattr(self, "{}_v{}".format(command, self.engine_ver))(operator=operator, **kwargs)

    def _validate_node_action(self, command, params):
        runtime = BambooDjangoRuntime()
        node = runtime.get_node(self.node_id)
        state = runtime.get_state_or_none(self.node_id)
        if command == "skip_cpg":
            flows = params.get("flow_ids")
            if (
                node.type != NodeType.ConditionalParallelGateway
                or not isinstance(flows, list)
                or not flows
                or any(not isinstance(flow, str) or flow not in node.targets for flow in flows)
                or len(set(flows)) != len(flows)
                or not node.converge_gateway_id
                or params.get("converge_gateway_id") != node.converge_gateway_id
            ):
                return _("请选择当前条件并行网关的有效出边和对应汇聚网关")
            if not state or state.name != bamboo_engine_states.FAILED or not state.version:
                return _("只能跳过执行失败的条件并行网关")
            if not runtime.get_sleep_process_info_with_current_node_id(self.node_id):
                return _("网关尚未就绪，请稍后重试")
        elif node.type == NodeType.SubProcess:
            return _("请使用子流程暂停或继续操作")
        elif command == "pause":
            if state and (state.name != bamboo_engine_states.READY or state.started_time is not None):
                return _("只能预约暂停尚未开始的节点")
        elif not state or state.name != bamboo_engine_states.SUSPENDED:
            return _("只能取消已暂停的节点预约")
        elif state.started_time is not None:
            can_resume = getattr(Engine, "can_resume_started_appointment", None)
            if node.type != NodeType.ServiceActivity or not can_resume or not can_resume(runtime):
                return _("当前引擎无法安全恢复已启动节点的回调等待")
        return None

    @ensure_return_is_dict
    def retry_v1(self, operator: str, **kwargs) -> dict:
        inputs = dict(kwargs["inputs"]) if isinstance(kwargs.get("inputs"), dict) else kwargs.get("inputs")
        if isinstance(inputs, dict):
            inputs.pop("__executor_proxy", None)
        return task_service.retry_activity(act_id=self.node_id, inputs=inputs)

    @ensure_return_is_dict
    def retry_v2(self, operator: str, **kwargs) -> dict:
        # 重试时校验节点执行代理人与参数变更状态，避免丢失或误用内部保留字段
        runtime = BambooDjangoRuntime()
        api_result = bamboo_engine_api.get_data(runtime=runtime, node_id=self.node_id)
        if not api_result.result:
            return api_result

        raw_inputs = kwargs.get("inputs")
        inputs = dict(raw_inputs) if isinstance(raw_inputs, dict) else {}
        inputs.pop("__executor_proxy", None)

        orig_inputs = api_result.data.get("inputs") or {}
        orig_proxy_entry = orig_inputs.get("__executor_proxy")
        orig_proxy = orig_proxy_entry.get("value") if isinstance(orig_proxy_entry, dict) else None

        if inputs and orig_proxy:
            internal_keys = {"__executor_proxy", "_escape_render_keys", "_loop", "_inner_loop"}
            orig_param_values = {
                k: v.get("value") if isinstance(v, dict) else v
                for k, v in orig_inputs.items()
                if k not in internal_keys
            }
            submitted_param_values = {k: v for k, v in inputs.items() if k not in internal_keys}
            inputs_modified = submitted_param_values != orig_param_values
            if operator == orig_proxy or not inputs_modified:
                inputs["__executor_proxy"] = orig_proxy

        if inputs:
            render_keys = list(inputs.get("_escape_render_keys", []))
            for k, v in orig_inputs.items():
                if isinstance(v, dict) and v.get("need_render") is False and k in inputs and k not in render_keys:
                    render_keys.append(k)
            if render_keys:
                inputs["_escape_render_keys"] = render_keys
        # 数据为空的情况传入 None, v2 engine api 不认为 {} 是空数据
        return bamboo_engine_api.retry_node(runtime=runtime, node_id=self.node_id, data=inputs or None)

    @ensure_return_is_dict
    def skip_v1(self, operator: str, **kwargs) -> dict:
        return task_service.skip_activity(self.node_id)

    @ensure_return_is_dict
    def skip_v2(self, operator: str, **kwargs) -> dict:
        return bamboo_engine_api.skip_node(runtime=BambooDjangoRuntime(), node_id=self.node_id)

    @ensure_return_is_dict
    def callback_v1(self, operator: str, **kwargs) -> dict:
        return task_service.callback(act_id=self.node_id, data=kwargs["data"])

    @ensure_return_is_dict
    def callback_v2(self, operator: str, **kwargs) -> dict:
        # 兼容 pipeline 引擎时期 callback 可以不传 version 的请求
        runtime = CallbackRuntime() if kwargs.get("child_event") else SingleCallbackRuntime()
        version = kwargs.get("version")
        if not version:
            version = runtime.get_state(self.node_id).version

        result = bamboo_engine_api.callback(runtime=runtime, node_id=self.node_id, version=version, data=kwargs["data"])
        # 在包装为接口响应之前按异常类型和写入阶段判断，避免派发后的异常文本触发重复回调。
        exc = result.exc
        self.callback_retryable = not runtime.write_started and (
            isinstance(exc, (OperationalError, InterfaceError, Schedule.DoesNotExist))
            or (
                isinstance(exc, bamboo_exceptions.InvalidOperationError)
                and str(exc) == f"can not find sleep process with current node id: {self.node_id}"
            )
        )
        return result

    @ensure_return_is_dict
    def skip_exg_v1(self, operator: str, **kwargs) -> dict:
        return task_service.skip_exclusive_gateway(gateway_id=self.node_id, flow_id=kwargs["flow_id"])

    @ensure_return_is_dict
    def skip_exg_v2(self, operator: str, **kwargs) -> dict:
        return bamboo_engine_api.skip_exclusive_gateway(
            runtime=BambooDjangoRuntime(), node_id=self.node_id, flow_id=kwargs["flow_id"]
        )

    @ensure_return_is_dict
    def skip_cpg_v1(self, operator: str, **kwargs) -> dict:
        return task_service.skip_conditional_parallel_gateway(
            gateway_id=self.node_id, flow_ids=kwargs["flow_ids"], converge_gateway_id=kwargs["converge_gateway_id"]
        )

    @ensure_return_is_dict
    def skip_cpg_v2(self, operator: str, **kwargs) -> dict:
        return bamboo_engine_api.skip_conditional_parallel_gateway(
            runtime=BambooDjangoRuntime(),
            node_id=self.node_id,
            flow_ids=kwargs["flow_ids"],
            converge_gateway_id=kwargs["converge_gateway_id"],
        )

    @ensure_return_is_dict
    def pause_v1(self, operator: str, **kwargs) -> dict:
        return task_service.pause_activity(self.node_id)

    @ensure_return_is_dict
    def pause_v2(self, operator: str, **kwargs) -> dict:
        return bamboo_engine_api.pause_node_appoint(runtime=BambooDjangoRuntime(), node_id=self.node_id)

    @ensure_return_is_dict
    def resume_v1(self, operator: str, **kwargs) -> dict:
        return task_service.resume_activity(self.node_id)

    @ensure_return_is_dict
    def resume_v2(self, operator: str, **kwargs) -> dict:
        return bamboo_engine_api.resume_node_appoint(runtime=BambooDjangoRuntime(), node_id=self.node_id)

    @ensure_return_is_dict
    def pause_subproc_v1(self, operator: str, **kwargs) -> dict:
        return task_service.pause_pipeline(self.node_id)

    @ensure_return_is_dict
    def pause_subproc_v2(self, operator: str, **kwargs) -> dict:
        return bamboo_engine_api.pause_pipeline(runtime=BambooDjangoRuntime(), pipeline_id=self.node_id)

    @ensure_return_is_dict
    def resume_subproc_v1(self, operator: str, **kwargs) -> dict:
        return task_service.resume_activity(self.node_id)

    @ensure_return_is_dict
    def resume_subproc_v2(self, operator: str, **kwargs) -> dict:
        return bamboo_engine_api.resume_pipeline(runtime=BambooDjangoRuntime(), pipeline_id=self.node_id)

    @ensure_return_is_dict
    def forced_fail_v1(self, operator: str, **kwargs) -> dict:
        return task_service.forced_fail(act_id=self.node_id, ex_data="forced fail by {}".format(operator))

    @ensure_return_is_dict
    def forced_fail_v2(self, operator: str, **kwargs) -> dict:
        return bamboo_engine_api.forced_fail_activity(
            runtime=BambooDjangoRuntime(),
            node_id=self.node_id,
            ex_data=kwargs.get("full_ex_data") or "The node has been terminated by {}.".format(operator),
            send_post_set_state_signal=kwargs.get("send_post_set_state_signal", True),
        )

    def retry_subprocess_v1(self, operator: str, **kwargs) -> dict:
        message = _("非法请求: 当前引擎不支持子流程重试, 请联系管理员升级 | retry_subprocess_v1")
        logger.error(message)
        return {
            "result": False,
            "message": message,
            "code": err_code.INVALID_OPERATION.code,
        }

    @ensure_return_is_dict
    def retry_subprocess_v2(self, operator: str, **kwargs) -> dict:
        return bamboo_engine_api.retry_subprocess(runtime=BambooDjangoRuntime(), node_id=self.node_id)

    def get_node_log(self, history_id: int) -> dict:
        if self.engine_ver not in self.VALID_ENGINE_VER:
            return self._unsupported_engine_ver_result()

        return getattr(self, "get_node_log_v{}".format(self.engine_ver))(history_id)

    def get_node_log_v1(self, history_id: int) -> dict:
        return {
            "result": True,
            "data": handle_plain_log(LogEntry.objects.plain_log_for_node(node_id=self.node_id, history_id=history_id)),
            "message": "",
        }

    def get_node_log_v2(self, history_id: int) -> dict:
        runtime = BambooDjangoRuntime()
        return {
            "result": True,
            "data": handle_plain_log(runtime.get_plain_log_for_node(node_id=self.node_id, history_id=history_id)),
            "message": "",
        }

    def _get_node_info(self, node_id: str, pipeline: dict, subprocess_stack: Optional[list] = None) -> dict:
        return get_node_at_path(node_id, pipeline, subprocess_stack)

    def get_node_data(
        self,
        username: str,
        subprocess_stack: List[str],
        component_code: Optional[str] = None,
        loop: Optional[int] = None,
        **kwargs,
    ) -> dict:
        if self.engine_ver not in self.VALID_ENGINE_VER:
            return self._unsupported_engine_ver_result()

        data = getattr(self, "get_node_data_v{}".format(self.engine_ver))(
            username=username, component_code=component_code, loop=loop, subprocess_stack=subprocess_stack, **kwargs
        )
        if data["result"] and isinstance(data["data"]["ex_data"], str):
            data["data"]["ex_data"] = handle_plain_log(data["data"]["ex_data"])

        return data

    def _prerender_node_data(
        self, pipeline_instance: PipelineInstance, subprocess_stack: List[str], username: str
    ) -> (bool, str, dict, dict):
        try:
            inputs = WebPipelineAdapter(pipeline_instance.execution_data).get_act_inputs(
                act_id=self.node_id,
                subprocess_stack=subprocess_stack,
                root_pipeline_data=get_pipeline_context(
                    pipeline_instance, obj_type="instance", data_type="data", username=username
                ),
                root_pipeline_context=get_pipeline_context(
                    pipeline_instance, obj_type="instance", data_type="context", username=username
                ),
            )
            outputs = {}
        except Exception:
            logger.exception(
                "_prerender_node_data(node_id:{}, subprocess_stack:{}, username: {}) fail".format(
                    self.node_id, subprocess_stack, username
                )
            )
            return False, "_prerender_node_data fail", {}, {}

        if not isinstance(inputs, dict):
            inputs = {}

        return True, "", inputs, outputs

    def _format_outputs(
        self,
        outputs: dict,
        component_code: str,
        pipeline_instance: PipelineInstance,
        subprocess_stack: Optional[list] = None,
        node_info: Optional[dict] = None,
    ) -> (bool, str, list):
        outputs_table = []
        if component_code:
            try:
                if node_info is None:
                    node_info = self._get_node_info(self.node_id, pipeline_instance.execution_data, subprocess_stack)
                version = node_info.get("component", {}).get("version")
                component = ComponentLibrary.get_component_class(component_code=component_code, version=version)
                outputs_format = component.outputs_format()
            except Exception:
                logger.exception(
                    "_format_outputs(node_id: {}, outputs: {}, component_code: {}) fail".format(
                        self.node_id, outputs, component_code
                    )
                )
                return False, "_format_outputs fail", []
            else:
                # for some special empty case e.g. ''
                outputs_data = outputs.get("outputs") or {}
                # 在标准插件定义中的预设输出参数
                archived_keys = []
                for outputs_item in outputs_format:
                    value = outputs_data.get(outputs_item["key"], "")
                    outputs_table.append(
                        {"name": outputs_item["name"], "key": outputs_item["key"], "value": value, "preset": True}
                    )
                    archived_keys.append(outputs_item["key"])
                # 其他输出参数
                for out_key, out_value in list(outputs_data.items()):
                    if out_key not in archived_keys:
                        outputs_table.append({"name": out_key, "key": out_key, "value": out_value, "preset": False})
        else:
            try:
                outputs_table = [
                    {"key": key, "value": val, "preset": False}
                    for key, val in list((outputs.get("outputs") or {}).items())
                ]
            except Exception:
                logger.exception(
                    "_format_outputs(node_id: {}, outputs: {}, component_code: {}) fail".format(
                        self.node_id, outputs, component_code
                    )
                )
                return False, "_format_outputs fail", []

        node_id_constants_map = {}
        try:
            # 尝试搜索并替换变量重命名的值
            pipeline = pipeline_instance.execution_data
            for subprocess_id in subprocess_stack or []:
                pipeline = pipeline["activities"][subprocess_id]["pipeline"]
            constants = pipeline.get("constants", {})

            for key, value in constants.items():
                # 只对输出进行重命名，如果变量来源非输出，则跳过
                if not value.get("source_type") == "component_outputs":
                    continue
                # 搜索这些新变量的来源
                source_info = value.get("source_info", {})
                # 查看来源中是否有自己
                if self.node_id in source_info.keys():
                    if len(source_info[self.node_id]) > 0:
                        # key = ${key}, key[2:-1] = key
                        node_id_constants_map[source_info[self.node_id][0]] = key[2:-1]
        except Exception as e:
            logger.exception("[_format_outputs]变量重命名格式化失败，error={}".format(e))
            return True, "", outputs_table

        for item in outputs_table:
            key = item.get("key")
            if key in node_id_constants_map.keys():
                # 替换key值
                item["key"] = node_id_constants_map[key]

        return True, "", outputs_table

    def get_node_data_v1(
        self,
        username: str,
        subprocess_stack: List[str],
        component_code: Optional[str] = None,
        loop: Optional[int] = None,
        **kwargs,
    ) -> dict:
        node_started = True
        inputs = {}
        outputs = {}
        try:
            detail = pipeline_api.get_status_tree(self.node_id)
        except pipeline_exceptions.InvalidOperationException:
            node_started = False
        else:
            # 最新 loop 执行记录，直接通过接口获取
            if loop is None or int(loop) >= detail["loop"]:
                try:
                    inputs = pipeline_api.get_inputs(self.node_id)
                except pipeline_engine_models.Data.DoesNotExist:
                    logger.exception("shield DoesNotExist in pipeline engine layer")
                    inputs = {}

                try:
                    outputs = pipeline_api.get_outputs(self.node_id)
                except pipeline_engine_models.Data.DoesNotExist:
                    logger.exception("shield DoesNotExist in pipeline engine layer")
                    outputs = {}
            # 历史 loop 记录，需要从 histories 获取，并取最新一次操作数据（如手动重试时重新填参）
            else:
                his_data = pipeline_api.get_activity_histories(node_id=self.node_id, loop=loop)
                if not his_data:
                    return _missing_loop_history(loop)
                inputs = his_data[-1]["inputs"]
                outputs = {"outputs": his_data[-1]["outputs"], "ex_data": his_data[-1]["ex_data"]}

        pipeline_instance = kwargs["pipeline_instance"]
        if not node_started:
            node_info = self._get_node_info(
                node_id=self.node_id, pipeline=pipeline_instance.execution_data, subprocess_stack=subprocess_stack
            )
            if node_info["type"] != "ServiceActivity":
                return {
                    "result": True,
                    "data": {"inputs": {}, "outputs": [], "ex_data": ""},
                    "message": "",
                    "code": err_code.SUCCESS.code,
                }

            success, err, inputs, outputs = self._prerender_node_data(
                pipeline_instance=pipeline_instance, subprocess_stack=subprocess_stack, username=username
            )
            if not success:
                return {
                    "result": False,
                    "data": {},
                    "message": err,
                    "code": err_code.UNKNOWN_ERROR.code,
                }

        # 根据传入的 component_code 对输出进行格式化
        success, err, outputs_table = self._format_outputs(
            outputs=outputs,
            component_code=component_code,
            pipeline_instance=pipeline_instance,
            subprocess_stack=subprocess_stack,
        )
        if not success:
            return {
                "result": False,
                "data": {},
                "message": err,
                "code": err_code.UNKNOWN_ERROR.code,
            }

        data = {"inputs": inputs, "outputs": outputs_table, "ex_data": outputs.pop("ex_data", "")}
        return {"result": True, "data": data, "message": "", "code": err_code.SUCCESS.code}

    def get_node_data_v2(
        self,
        username: str,
        subprocess_stack: List[str],
        component_code: Optional[str] = None,
        loop: Optional[int] = None,
        **kwargs,
    ) -> dict:
        runtime = BambooDjangoRuntime()
        result = bamboo_engine_api.get_children_states(runtime=runtime, node_id=self.node_id)
        if not result.result:
            logger.exception("bamboo_engine_api.get_children_states fail")
            return {
                "result": False,
                "data": {},
                "message": "{}: {}".format(result.message, result.exc),
                "code": err_code.UNKNOWN_ERROR.code,
            }

        state = result.data
        # 已执行的节点直接获取执行数据
        inputs = {}
        outputs = {}
        pipeline_instance = kwargs["pipeline_instance"]
        node_info = self._get_node_info(
            node_id=self.node_id, pipeline=pipeline_instance.execution_data, subprocess_stack=subprocess_stack
        )

        node_code = node_info.get("component", {}).get("code")

        if state:
            # 获取最新的执行数据
            if loop is None or int(loop) >= state[self.node_id]["loop"]:
                result = bamboo_engine_api.get_execution_data(runtime=runtime, node_id=self.node_id)
                if not result.result:
                    logger.exception("bamboo_engine_api.get_execution_data fail")

                    # 对上层屏蔽执行数据不存在的场景
                    if isinstance(result.exc, bamboo_exceptions.NotFoundError):
                        return {
                            "result": True,
                            "data": {"inputs": {}, "outputs": [], "ex_data": ""},
                            "message": "",
                            "code": err_code.SUCCESS.code,
                        }
                    else:
                        return {
                            "result": False,
                            "data": {},
                            "message": "{}: {}".format(result.message, result.exc),
                            "code": err_code.UNKNOWN_ERROR.code,
                        }

                data = result.data
                if node_info["type"] == "SubProcess":
                    # remove prefix '${' and subfix '}' in subprocess execution input
                    inputs = {k[2:-1]: v for k, v in data["inputs"].items()}
                elif (
                    node_info["type"] == "ServiceActivity"
                    and node_code == "subprocess_plugin"
                    and kwargs.get("subprocess_simple_inputs")
                ):
                    raw_inputs = data["inputs"]["subprocess"]["pipeline"]["constants"]
                    inputs = {key[2:-1]: value.get("value") for key, value in raw_inputs.items()}
                else:
                    inputs = data["inputs"]
                outputs = data["outputs"]
                outputs = {"outputs": outputs, "ex_data": outputs.get("ex_data")}
            # 读取历史记录
            else:
                result = bamboo_engine_api.get_node_histories(runtime=runtime, node_id=self.node_id, loop=loop)
                if not result.result:
                    logger.exception("bamboo_engine_api.get_node_histories fail")
                    return {
                        "result": False,
                        "data": {},
                        "message": "{}: {}".format(result.message, result.exc),
                        "code": err_code.UNKNOWN_ERROR.code,
                    }

                hist = result.data
                if hist:
                    if (
                        node_info["type"] == "ServiceActivity"
                        and node_code == "subprocess_plugin"
                        and kwargs.get("subprocess_simple_inputs")
                    ):
                        raw_inputs = hist[-1]["inputs"]["subprocess"]["pipeline"]["constants"]
                        inputs = {key[2:-1]: value.get("value") for key, value in raw_inputs.items()}
                    else:
                        inputs = hist[-1]["inputs"]
                    outputs = hist[-1]["outputs"]
                    outputs = {"outputs": outputs, "ex_data": outputs.get("ex_data")}
        # 未执行节点需要实时渲染
        else:
            if node_info["type"] not in {"ServiceActivity", "SubProcess"}:
                return {
                    "result": True,
                    "data": {"inputs": {}, "outputs": [], "ex_data": ""},
                    "message": "",
                    "code": err_code.SUCCESS.code,
                }
            try:
                root_pipeline_data = get_pipeline_context(
                    pipeline_instance, obj_type="instance", data_type="data", username=username
                )
                system_obj = SystemObject(root_pipeline_data)
                root_pipeline_context = {"${_system}": {"type": "plain", "value": system_obj}}
                root_pipeline_context.update(
                    {
                        key: {"type": "plain", "value": value}
                        for key, value in get_project_constants_context(kwargs["project_id"]).items()
                    }
                )
                existing_context_values = runtime.get_context(pipeline_instance.instance_id)
                root_pipeline_context.update(
                    {
                        context_value.key: {"type": "plain", "value": context_value.value}
                        for context_value in existing_context_values
                        if context_value.type == ContextValueType.PLAIN
                    }
                )

                formatted_pipeline = format_web_data_to_pipeline_for_node(
                    pipeline_instance.execution_data,
                    node_id=self.node_id,
                    subprocess_stack=subprocess_stack,
                )
                try:
                    preview_inputs = preview_node_inputs(
                        runtime=runtime,
                        pipeline=formatted_pipeline,
                        node_id=self.node_id,
                        subprocess_stack=subprocess_stack,
                        root_pipeline_data=root_pipeline_data,
                        parent_params=root_pipeline_context,
                        subprocess_simple_inputs=kwargs.get("subprocess_simple_inputs"),
                    )
                except Exception as e:
                    message = _(f"节点数据请求失败: 请重试, 如多次失败可联系管理员处理. {e} | get_node_data_v2")
                    logger.exception(message)
                    return {
                        "result": False,
                        "data": {},
                        "message": message,
                        "code": err_code.UNKNOWN_ERROR.code,
                    }

                if node_info["type"] == "SubProcess":
                    # remove prefix '${' and subfix '}' in subprocess execution input
                    inputs = {k[2:-1]: v for k, v in preview_inputs.items()}
                elif (
                    node_info["type"] == "ServiceActivity"
                    and node_code == "subprocess_plugin"
                    and kwargs.get("subprocess_simple_inputs")
                ):
                    inputs = {k[2:-1]: v for k, v in preview_inputs.items()}
                else:
                    inputs = preview_inputs

            except Exception as err:
                return {
                    "result": False,
                    "data": {},
                    "message": err,
                    "code": err_code.UNKNOWN_ERROR.code,
                }

        # 根据传入的 component_code 对输出进行格式化
        success, err, outputs_table = self._format_outputs(
            outputs=outputs,
            node_info=node_info,
            component_code=component_code,
            pipeline_instance=pipeline_instance,
            subprocess_stack=subprocess_stack,
        )
        if not success:
            return {
                "result": False,
                "data": {},
                "message": err,
                "code": err_code.UNKNOWN_ERROR.code,
            }
        need_render_data = node_info.get("component", {}).get("data", {})
        for k, v in need_render_data.items():
            if v.get("need_render") is False and k in inputs:
                inputs[k] = v["value"]
        data = {"inputs": inputs, "outputs": outputs_table, "ex_data": outputs.pop("ex_data", "")}
        return {
            "result": True,
            "data": data,
            "message": "",
            "code": err_code.SUCCESS.code,
        }

    def get_node_detail(
        self,
        username: str,
        subprocess_stack: List[str],
        component_code: Optional[str] = None,
        loop: Optional[int] = None,
        **kwargs,
    ) -> dict:
        if self.engine_ver not in self.VALID_ENGINE_VER:
            return self._unsupported_engine_ver_result()

        detail = getattr(self, "get_node_detail_v{}".format(self.engine_ver))(
            username=username, component_code=component_code, loop=loop, subprocess_stack=subprocess_stack, **kwargs
        )
        if detail["result"]:
            for hist in detail["data"].get("histories", []):
                if isinstance(hist.get("ex_data"), str):
                    hist["ex_data"] = handle_plain_log(hist["ex_data"])

        return detail

    def _assemble_histroy_detail(self, detail: dict, histories: list):
        # index 为 -1 表示当前 loop 的最新一次重试执行，历史 loop 最终状态一定是 FINISHED
        # deepcopy 是为了不在 format_pipeline_status 中修改原数据
        current_loop = deepcopy(histories[-1])
        current_loop["state"] = bamboo_engine_states.FINISHED
        format_pipeline_status(current_loop)
        detail.update(
            {
                "start_time": current_loop["start_time"],
                "finish_time": current_loop["finish_time"],
                "elapsed_time": current_loop["elapsed_time"],
                "loop": current_loop["loop"],
                "skip": current_loop["skip"],
                "state": current_loop["state"],
            }
        )
        # index 非 -1 表示当前 loop 的重试记录
        detail["histories"] = histories[:-1]

    def get_node_detail_v1(
        self,
        username: str,
        subprocess_stack: List[str],
        component_code: Optional[str] = None,
        loop: Optional[int] = None,
        **kwargs,
    ) -> dict:
        act_start = True
        detail = {}
        # 首先获取最新一次执行详情
        try:
            detail = pipeline_api.get_status_tree(self.node_id)
        except pipeline_exceptions.InvalidOperationException:
            act_start = False

        if not act_start:
            pipeline_instance = kwargs["pipeline_instance"]
            node = self._get_node_info(
                node_id=self.node_id, pipeline=pipeline_instance.execution_data, subprocess_stack=subprocess_stack
            )
            detail.update(
                {
                    "name": node["name"],
                    "error_ignorable": node.get("error_ignorable", False),
                    "state": pipeline_states.READY,
                }
            )
        else:
            format_pipeline_status(detail)
            # 默认只请求最后一次循环结果
            if loop is None or int(loop) >= detail["loop"]:
                loop = detail["loop"]
                detail["history_id"] = -1
                detail["histories"] = pipeline_api.get_activity_histories(node_id=self.node_id, loop=loop)
            # 如果用户传了 loop 参数，并且 loop 小于当前节点已循环次数 detail['loop']，则从历史数据获取结果
            else:
                histories = pipeline_api.get_activity_histories(node_id=self.node_id, loop=loop)
                if not histories:
                    return _missing_loop_history(loop)
                self._assemble_histroy_detail(detail=detail, histories=histories)
                detail["history_id"] = histories[-1]["history_id"]

            for hist in detail["histories"]:
                # 重试记录必然是因为失败才重试
                hist.setdefault("state", pipeline_states.FAILED)
                format_pipeline_status(hist)

        if "error_ignorable" in detail:
            detail["error_ignored"] = detail["error_ignorable"]
        return {"result": True, "data": detail, "message": "", "code": err_code.SUCCESS.code}

    def get_node_detail_v2(
        self,
        username: str,
        subprocess_stack: List[str],
        component_code: Optional[str] = None,
        loop: Optional[int] = None,
        **kwargs,
    ) -> dict:
        runtime = BambooDjangoRuntime()
        result = bamboo_engine_api.get_children_states(runtime=runtime, node_id=self.node_id)
        if not result.result:
            logger.exception("bamboo_engine_api.get_children_states fail")
            return {
                "result": False,
                "data": {},
                "message": "{}: {}".format(result.message, result.exc),
                "code": err_code.UNKNOWN_ERROR.code,
            }

        detail = result.data
        pipeline_instance = kwargs["pipeline_instance"]
        node_info = self._get_node_info(
            node_id=self.node_id, pipeline=pipeline_instance.execution_data, subprocess_stack=subprocess_stack
        )
        node_code = node_info.get("component", {}).get("code")
        # 节点已经执行
        if detail:
            detail = detail[self.node_id]
            # 默认只请求最后一次循环结果
            format_pipeline_status(detail)
            if loop is None or int(loop) >= detail["loop"]:
                loop = detail["loop"]
                hist_result = bamboo_engine_api.get_node_histories(runtime=runtime, node_id=self.node_id, loop=loop)
                if not hist_result.result:
                    logger.exception("bamboo_engine_api.get_node_histories fail")
                    return {
                        "result": False,
                        "data": {},
                        "message": "{}: {}".format(hist_result.message, hist_result.exc),
                        "code": err_code.UNKNOWN_ERROR.code,
                    }
                for hist in hist_result.data:
                    hist["ex_data"] = hist.get("outputs", {}).get("ex_data", "")
                detail["histories"] = hist_result.data
                detail["history_id"] = -1
            # 如果用户传了 loop 参数，并且 loop 小于当前节点已循环次数，则从历史数据获取结果
            else:
                hist_result = bamboo_engine_api.get_node_histories(runtime=runtime, node_id=self.node_id, loop=loop)
                if not hist_result.result:
                    logger.exception("bamboo_engine_api.get_node_histories fail")
                    return {
                        "result": False,
                        "data": {},
                        "message": "{}: {}".format(hist_result.message, hist_result.exc),
                        "code": err_code.UNKNOWN_ERROR.code,
                    }
                if not hist_result.data:
                    return _missing_loop_history(loop)
                self._assemble_histroy_detail(detail=detail, histories=hist_result.data)
                detail["history_id"] = hist_result.data[-1]["id"]
                detail["version"] = hist_result.data[-1]["version"]

            for hist in detail["histories"]:
                # 重试记录必然是因为失败才重试
                if (
                    node_info["type"] == "ServiceActivity"
                    and node_code == "subprocess_plugin"
                    and kwargs.get("subprocess_simple_inputs")
                ):
                    # 对于独立子流程节点要重新渲染输出
                    raw_inputs = hist["inputs"]["subprocess"]["pipeline"]["constants"]
                    hist["inputs"] = {key[2:-1]: value.get("value") for key, value in raw_inputs.items()}
                hist.setdefault("state", bamboo_engine_states.FAILED)
                hist["history_id"] = hist["id"]
                format_pipeline_status(hist)
        # 节点未执行
        else:
            detail.update(
                {
                    "name": node_info["name"],
                    "error_ignorable": node_info.get("error_ignorable", False),
                    "state": bamboo_engine_states.READY,
                }
            )

        return {"result": True, "data": detail, "message": "", "code": err_code.SUCCESS.code}

    def get_outputs(self):
        if self.engine_ver not in self.VALID_ENGINE_VER:
            return self._unsupported_engine_ver_result()

        return getattr(self, "get_outputs_v{}".format(self.engine_ver))()

    def get_outputs_v1(self):
        try:
            outputs = pipeline_api.get_outputs(self.node_id)
        except Exception:
            logger.exception("pipeline_api.get_outputs(node_id={}) fail".format(self.node_id))
            outputs = {}

        return {"result": True, "data": outputs, "message": "", "code": err_code.SUCCESS.code}

    def get_outputs_v2(self):
        runtime = BambooDjangoRuntime()
        outputs_result = bamboo_engine_api.get_execution_data_outputs(runtime=runtime, node_id=self.node_id)

        if not outputs_result.result:
            logger.exception("bamboo_engine_api.get_execution_data_outputs fail")
            return {
                "result": False,
                "data": {},
                "message": "{}: {}".format(outputs_result.message, outputs_result.exc),
                "code": err_code.UNKNOWN_ERROR.code,
            }

        return {"result": True, "data": outputs_result.data, "message": "", "code": err_code.SUCCESS.code}
