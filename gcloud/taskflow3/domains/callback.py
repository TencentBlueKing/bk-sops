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
import logging

from bamboo_engine import states
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from pipeline.eri.models import Schedule as DBSchedule
from pipeline.eri.runtime import BambooDjangoRuntime

from gcloud.constants import CallbackStatus
from gcloud.taskflow3.domains.dispatchers import NodeCommandDispatcher
from gcloud.taskflow3.models import TaskCallBackRecord, TaskFlowRelation
from gcloud.utils.redis_lock import redis_lock
from gcloud.utils.validate import OutboundCallbackValidator, OutboundRequestValidationError, safe_outbound_request

logger = logging.getLogger("root")


class TaskCallBacker:
    def __init__(self, task_id, *args, **kwargs):
        self.task_id = task_id
        self.record = TaskCallBackRecord.objects.filter(task_id=self.task_id).first()
        self.record_extra_info = json.loads(self.record.extra_info)
        self.extra_info = {"task_id": self.task_id, **self.record_extra_info, **kwargs}

    def check_record_existence(self):
        return True if self.record else False

    def update_record(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self.record, key, value)
        self.record.save(update_fields=list(kwargs.keys()))

    def callback(self):
        """
        :return: 返回True代表回调成功，False代表回调失败，None代表忽略本次回调
        """
        if self.record.url:
            return self._url_callback()
        return self._subprocess_callback()

    def _subprocess_callback(self):
        try:
            node_id, version, engine_ver = (
                self.extra_info["node_id"],
                self.extra_info["node_version"],
                self.extra_info["engine_ver"],
            )
            with redis_lock(settings.redis_inst, key=f"sc_{node_id}_{version}") as (acquired_result, err):
                if not acquired_result:
                    # 如果对应节点已经在回调，则直接忽略本次回调
                    logger.error(f"[TaskCallBacker _subprocess_callback] get lock error: {err}")
                    return None
                runtime = BambooDjangoRuntime()
                node_state = runtime.get_state(node_id)
                if node_state.name not in [states.RUNNING, states.FAILED]:
                    raise ValidationError(f"node state is not running or failed, but {node_state.name}")
                if node_state.version != version:
                    raise ValidationError(f"node version is not {version}, but {node_state.version}")
                if node_state.name == states.FAILED:
                    if self.extra_info["task_success"] is False:
                        logger.info(
                            f"[TaskCallBacker _subprocess_callback] info: child task not success: {self.task_id}"
                        )
                        return True
                    schedule = runtime.get_schedule_with_node_and_version(node_id, version)
                    DBSchedule.objects.filter(id=schedule.id).update(expired=False)
                    # FAILED 状态需要转换为 READY 之后才能转换为 RUNNING
                    runtime.set_state(node_id=node_id, version=version, to_state=states.READY)
                    runtime.set_state(node_id=node_id, version=version, to_state=states.RUNNING)
                parent_task_id = TaskFlowRelation.objects.filter(task_id=self.task_id).first().parent_task_id
                dispatcher = NodeCommandDispatcher(engine_ver=engine_ver, node_id=node_id, taskflow_id=parent_task_id)
                dispatcher.dispatch(command="callback", operator="", version=version, data=self.extra_info)
        except Exception as e:
            message = f"[TaskCallBacker _subprocess_callback] error: {e}, with data {self.record.extra_info}"
            logger.exception(message)
        else:
            logger.info(f"[TaskCallBacker _subprocess_callback] data: {self.record.extra_info}, callback success.")
        return True

    def _url_callback(self):
        with redis_lock(settings.redis_inst, key=f"url_callback_lock_{self.task_id}") as (acquired_result, err):
            if not acquired_result:
                # 如果对应节点已经在回调，则直接忽略本次回调
                logger.error(f"[TaskCallBacker _url_callback] get lock error: {err}")
                return None
            url = self.record.url
            callback_version = self.record_extra_info.get("callback_version")
            payload_kwargs = (
                {"json": self.extra_info}
                if callback_version == TaskCallBackRecord.CALLBACK_VERSION_V2
                else {"data": self.extra_info}
            )
            try:
                # Let DNS failures propagate to the existing Celery retry path.
                response = safe_outbound_request(
                    method="POST",
                    url=url,
                    validator=lambda target_url: OutboundCallbackValidator.validate(
                        target_url, raise_on_dns_error=True
                    ),
                    max_redirects=0,
                    timeout=10,
                    **payload_kwargs,
                )
            except OutboundRequestValidationError:
                # 白名单拦截是确定结果，重试不会成功：直接记为失败并写明原因，返回 None 停止重试
                logger.error("[TaskCallBacker _url_callback] task_id=%s host is not allowed", self.task_id)
                self.update_record(
                    extra_info=json.dumps(
                        {**self.record_extra_info, "callback_error": "callback_url host is not allowed"}
                    ),
                    status=CallbackStatus.FAIL.value,
                    callback_time=timezone.now(),
                )
                return None
            if 200 <= response.status_code < 300:
                return True
            logger.warning("Task callback failed: task_id=%s status_code=%s", self.task_id, response.status_code)
            return False
