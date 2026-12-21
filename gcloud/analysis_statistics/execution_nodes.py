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

# 从实例快照、当前状态和历史记录还原执行区间。

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from django.conf import settings
from django.db.models import F
from pipeline.component_framework.library import ComponentLibrary
from pipeline.engine.models import History, Status
from pipeline.eri.models import ExecutionHistory, State

from gcloud.core.models import EngineConfig
from gcloud.taskflow3.models import TaskCallBackRecord, TaskFlowInstance, TaskFlowRelation

CATEGORIES = {
    "bk_approve": "approval",
    "bk_approve_new": "approval",
    "pause_node": "manual",
    "sleep_timer": "timer",
    "bk_notify": "notification",
    "subprocess_plugin": "subprocess",
}
EXCLUDED = {"approval", "manual", "timer", "agent", "subprocess", "control"}


@dataclass
class Attempt:
    key: str
    start: datetime
    end: datetime
    attrs: dict
    parent: str = ""


def effective_ms(attempts, start, end):
    """有效叶节点区间的并集，按任务边界裁剪，避免重复计算并行时间。"""
    cursor = start
    elapsed = 0
    for attempt in sorted(attempts, key=lambda item: item.start):
        if attempt.attrs["node.category"] in EXCLUDED or attempt.attrs["node.skipped"]:
            continue
        left = max(cursor, attempt.start)
        right = min(attempt.end, end)
        if right > left:
            elapsed += (right - left).total_seconds()
            cursor = right
    return round(elapsed * 1000)


def definitions(tree, parent="", depth=0):
    for node_id, node in tree.get("gateways", {}).items():
        yield node_id, {
            "node.id": node_id,
            "node.name": node.get("name"),
            "node.type": node.get("type"),
            "node.category": "control",
            "node.parent_id": parent,
            "node.subprocess_depth": depth,
            "node.is_container": False,
            "node.is_leaf": False,
        }
    for node_id, node in tree.get("activities", {}).items():
        component = node.get("component") or {}
        code = component.get("code", "")
        version = component.get("version", "legacy")
        remote = code == "remote_plugin"
        if remote:
            data = component.get("data") or {}
            code = (data.get("plugin_code") or {}).get("value", code)
            version = (data.get("plugin_version") or {}).get("value", version)
        code = code if isinstance(code, str) else "remote_plugin"
        version = version if isinstance(version, str) else "legacy"
        plugin = None if remote else ComponentLibrary.components.get(code, {}).get(version)
        if node["type"] == "SubProcess":
            category = "subprocess"
        elif code in settings.TASK_TRACE_AGENT_PLUGINS:
            category = "agent"
        else:
            category = CATEGORIES.get(code, "automation")
        yield node_id, {
            "node.id": node_id,
            "node.name": node.get("name", ""),
            "node.type": node["type"],
            "node.template_node_id": node.get("template_node_id"),
            "node.parent_id": parent,
            "node.subprocess_depth": depth,
            "node.category": category,
            "node.is_human_interaction": category in {"approval", "manual"},
            "node.is_agent_call": category == "agent",
            "node.wait_type": category if category in {"approval", "manual", "timer"} else None,
            "node.is_container": category == "subprocess",
            "node.is_leaf": category != "subprocess",
            "node.category_version": 1,
            "plugin.name": str(getattr(plugin, "name", "")),
            "plugin.group": str(getattr(plugin, "group_name", "")),
            "plugin.code": code,
            "plugin.version": version,
            "plugin.type": "bk_plugin" if remote else "builtin",
        }
        if node["type"] == "SubProcess":
            yield from definitions(node["pipeline"], node_id, depth + 1)


def batches(keys):
    keys = list(keys)
    for offset in range(0, len(keys), 500):
        yield keys[offset : offset + 500]


def execution_rows(tasks, nodes):
    """独立子流程与主任务一起分批读取。只取状态字段，避免反序列化执行参数。"""
    times = ("started_time", "archived_time", "loop", "skip")
    engines = defaultdict(list)
    for pk, task in tasks.items():
        engines[task.engine_ver].append(pk)
    for engine, task_ids in engines.items():
        v2 = engine == EngineConfig.ENGINE_VER_V2
        if v2:
            for roots in batches(tasks[pk].pipeline_instance.instance_id for pk in task_ids):
                yield from State.objects.filter(root_id__in=roots).values(
                    "node_id", "version", "retry", "inner_loop", "error_ignored", *times, status=F("name")
                ).iterator()
        for ids in batches(node_id for pk in task_ids for node_id in nodes[pk]):
            if v2:
                yield from ExecutionHistory.objects.filter(node_id__in=ids).values(
                    "node_id", "version", "retry", "id", *times
                ).iterator()
            else:
                yield from Status.objects.filter(pk__in=ids).values(
                    "version", "retry", *times, node_id=F("id"), status=F("state")
                )
                yield from History.objects.filter(identifier__in=ids).values(
                    "id", *times, node_id=F("identifier")
                ).iterator()


def task_attempts(task, nodes, grouped):
    attempts = defaultdict(list)
    for node_id in nodes:
        rows = grouped.pop(node_id, [])
        rows.sort(key=lambda row: (row["started_time"], "status" in row, row.get("id", 0)))
        for i, row in enumerate(rows):
            start = row["started_time"]
            end = row["archived_time"]
            status = row.get("status")
            if not end:
                if not task.pipeline_instance.is_revoked:
                    continue
                end = task.pipeline_instance.finish_time
                status = "REVOKED"
            if not end or end < start:
                continue
            if not status:
                # 历史表无单独的结果列。同轮重试或跳过前是失败，新一轮重入前已完成。
                following = rows[i + 1] if i + 1 < len(rows) else None
                status = "UNKNOWN" if not following else ("FAILED" if following["loop"] == row["loop"] else "FINISHED")
            key = f"{task.id}:{node_id}:{row.get('id', 'current')}"
            attrs = {
                **nodes[node_id],
                "node.execution_id": key,
                "node.task_id": task.id,
                "node.status": status,
                "node.loop": row["loop"],
                "node.inner_loop": row.get("inner_loop"),
                "node.retry": row.get("retry"),
                "node.version": row.get("version"),
                "node.skipped": row["skip"],
                "node.error_ignored": row.get("error_ignored"),
                "node.duration_ms": round((end - start).total_seconds() * 1000),
            }
            attempts[node_id].append(Attempt(key, start, end, attrs))
    return attempts


def collect_attempts(root):
    """独立子流程按回调中的节点版本挂到对应调用，根任务仅汇总一次。"""
    tasks = {root.id: root}
    relations = dict(TaskFlowRelation.objects.filter(root_task_id=root.id).values_list("task_id", "parent_task_id"))
    callbacks = {}
    if relations:
        children = TaskFlowInstance.objects.filter(
            pk__in=relations, project_id=root.project_id, is_child_taskflow=True
        ).select_related("pipeline_instance__execution_snapshot")
        tasks.update((child.id, child) for child in children if child.pipeline_instance_id)
        if relations.keys() - tasks.keys():
            raise ValueError("Missing independent subprocess")
        callbacks = {
            pk: json.loads(info)
            for pk, info in TaskCallBackRecord.objects.filter(task_id__in=relations, url="").values_list(
                "task_id", "extra_info"
            )
        }

    definitions_by_task = {pk: dict(definitions(task.pipeline_instance.execution_data)) for pk, task in tasks.items()}
    grouped = defaultdict(list)
    for row in execution_rows(tasks, definitions_by_task):
        if row["started_time"]:
            grouped[row["node_id"]].append(row)
    executions = {pk: task_attempts(task, definitions_by_task[pk], grouped) for pk, task in tasks.items()}
    for pk, nodes in executions.items():
        depth = 0
        ancestor = pk
        while ancestor in relations:
            depth += 1
            if depth > len(relations):
                raise ValueError("Invalid task relation cycle")
            ancestor = relations[ancestor]
        for attempts in nodes.values():
            for item in attempts:
                item.attrs["node.subprocess_depth"] += depth
                item.attrs["async_task.is_child"] = pk != root.id
                if pk != root.id:
                    item.attrs["async_task.parent_task_id"] = relations[pk]
                parent_id = item.attrs["node.parent_id"]
                if parent_id:
                    # 同一个子流程可能被多次执行，按实际包含区间选取父节点。
                    candidates = nodes.get(parent_id, ())
                    parent = next((p for p in candidates if p.start <= item.start and p.end >= item.end), None)
                elif pk in relations:
                    callback = callbacks.get(pk, {})
                    parent_id = callback.get("node_id")
                    item.attrs["node.parent_id"] = parent_id
                    candidates = executions.get(relations[pk], {}).get(parent_id, ())
                    parent = next(
                        (p for p in candidates if p.attrs["node.version"] == callback.get("node_version")), None
                    )
                else:
                    parent = None
                if parent:
                    item.parent = parent.key
                yield item
