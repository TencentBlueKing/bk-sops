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
from datetime import datetime, timedelta

import pytz
from django.utils import timezone
from pipeline.eri.models import ExecutionData, Node

from gcloud.taskflow3.models import TaskFlowInstance


def _deadline(root_id, started, timing):
    if timing.isdigit():
        return started + timedelta(seconds=int(timing)) if started else None
    if len(timing) == 24 and timing[19] == "+" and timing[20:].isdigit():
        return datetime.strptime(timing, "%Y-%m-%d %H:%M:%S%z")
    if len(timing) != 19:
        return None
    zone = (
        TaskFlowInstance.objects.filter(pipeline_instance__instance_id=root_id, is_deleted=False)
        .values_list("project__time_zone", flat=True)
        .first()
    )
    if zone:
        return pytz.timezone(zone).localize(datetime.strptime(timing, "%Y-%m-%d %H:%M:%S"))


def _json_field(raw, key):
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return data.get(key) if isinstance(data, dict) else None


def is_waiting_for_timer(root_id, state):
    """仅在能够确认定时器尚未到期时排除静默告警。"""
    # 使用已解析的执行输入。旧任务输出含 pickle，不在扫描时反序列化。
    detail = Node.objects.filter(node_id=state.node_id).values_list("detail", flat=True).first()
    if _json_field(detail, "code") != "sleep_timer":
        return False
    inputs = (
        ExecutionData.objects.filter(node_id=state.node_id, inputs_serializer="json")
        .values_list("inputs", flat=True)
        .first()
    )
    timing = _json_field(inputs, "bk_timing")
    if timing is None:
        return False
    try:
        deadline = _deadline(root_id, state.started_time, str(timing))
        return deadline is not None and timezone.now() < deadline
    except (TypeError, ValueError, OverflowError, pytz.UnknownTimeZoneError):
        return False
