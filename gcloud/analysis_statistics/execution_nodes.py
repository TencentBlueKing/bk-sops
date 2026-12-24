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
from bisect import bisect_right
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


@dataclass(slots=True)
class Attempt:
    key: str
    start: datetime
    end: datetime
    attrs: dict
    parent: str = ""


def classification_policy():
    from gcloud.analysis_statistics.service import _get_excluded_component_codes

    return {
        "version": 2,
        "agent_prefixes": list(settings.TASK_TRACE_AGENT_PLUGIN_PREFIXES),
        "manual": sorted(set(_get_excluded_component_codes())),
        "agent": sorted(settings.TASK_TRACE_AGENT_PLUGINS),
        "categories": dict(CATEGORIES),
        "excluded": sorted(EXCLUDED),
    }


def effective_ms(attempts, start, end, excluded=EXCLUDED):
    """有效叶节点区间的并集，按任务边界裁剪，避免重复计算并行时间。"""
    cursor = start
    elapsed = 0
    for attempt in sorted(attempts, key=lambda item: item.start):
        if attempt.attrs["node.category"] in excluded or attempt.attrs["node.skipped"]:
            continue
        left = max(cursor, attempt.start)
        right = min(attempt.end, end)
        if right > left:
            elapsed += (right - left).total_seconds()
            cursor = right
    return round(elapsed * 1000)


def definitions(tree, policy, parent="", depth=0):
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
        elif code in policy["manual"] and policy["categories"].get(code) not in policy["excluded"]:
            category = "manual"
        elif code in policy["agent"] or (remote and code.startswith(tuple(policy.get("agent_prefixes", ())))):
            category = "agent"
        else:
            category = policy["categories"].get(code, "automation")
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
            "node.category_version": policy["version"],
            "plugin.name": str(getattr(plugin, "name", "")),
            "plugin.group": str(getattr(plugin, "group_name", "")),
            "plugin.code": code,
            "plugin.version": version,
            "plugin.type": "bk_plugin" if remote else "builtin",
        }
        if node["type"] == "SubProcess":
            yield from definitions(node["pipeline"], policy, node_id, depth + 1)


def exclusive_paths(tree):
    """仅保留互斥网关所在层的连线，普通流程无需复制拓扑。"""
    for node in tree.get("activities", {}).values():
        if node.get("type") == "SubProcess":
            yield from exclusive_paths(node["pipeline"])
    exclusive = {key for key, node in tree.get("gateways", {}).items() if node.get("type") == "ExclusiveGateway"}
    if not exclusive:
        return
    successors = defaultdict(list)
    incoming = defaultdict(int)
    flows = tree.get("flows")
    if not isinstance(flows, dict):
        return
    for flow in flows.values():
        if not isinstance(flow, dict) or not all(isinstance(flow.get(k), str) for k in ("source", "target")):
            return
        source, target = flow["source"], flow["target"]
        successors[source].append(target)
        incoming[target] += 1
    yield exclusive, successors, incoming


def unvisited_nodes(paths, nodes, executions):
    """单次互斥选择且能唯一确认已走分支时，排除其他分支到汇聚前的独占节点。"""
    skipped = set()
    for exclusive, successors, incoming in paths:
        pending = []
        for gateway in exclusive:
            attempts = executions.get(gateway, ())
            if len(attempts) != 1:
                continue
            attrs = attempts[0].attrs
            if (
                attrs["node.status"] != "FINISHED"
                or attrs["node.loop"] != 1
                or attrs["node.retry"]
                or attrs["node.skipped"]
            ):
                continue
            targets = successors[gateway]
            visited = [target for target in targets if target in executions]
            if len(visited) == 1 and incoming[visited[0]] == 1:
                pending.extend(targets)
        while pending:
            key = pending.pop()
            if key in executions or key in skipped or key not in nodes or incoming[key] != 1:
                continue
            skipped.add(key)
            pending.extend(successors[key])
    # definitions 按父容器在前的顺序生成，未进入的子流程内也不会执行。
    if skipped:
        for key, attrs in nodes.items():
            if key not in executions and attrs.get("node.parent_id") in skipped:
                skipped.add(key)
    return skipped


def batches(keys):
    keys = list(keys)
    for offset in range(0, len(keys), 500):
        yield keys[offset : offset + 500]


def execution_rows(tasks, nodes, checkpoint):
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
                checkpoint()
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
            checkpoint()


def has_attempt_gap(rows, engine_ver):
    """已有执行证据时核对轮次和重试次数，不推断未走到的分支。"""
    current = next((row for row in rows if "status" in row), None)
    if not current:
        # 仅剩历史记录时，最后一次执行的结果和耗时均无法还原。
        return True
    if len(rows) == 1:
        return current["skip"] or current["loop"] > 1 or current["retry"] > 0

    loops = {row["loop"] for row in rows}
    if len(loops) != current["loop"] or min(loops) != 1 or max(loops) != current["loop"]:
        return True
    if engine_ver == EngineConfig.ENGINE_VER_V1:
        # V1 重试数跨轮累计，每一轮都应有实际执行记录，跳过标记不能替代它。
        actual = [row["loop"] for row in rows if not row["skip"]]
        return set(actual) != loops or len(actual) < len(loops) + current["retry"]

    # V2 跳过和跳过前的失败共享 (loop, retry)，每个跳过标记必须有对应的实际执行。
    attempts = {(row["loop"], row["retry"]) for row in rows if not row["skip"]}
    for row in rows:
        loop, retry = row["loop"], row["retry"]
        if row["skip"] and (loop, retry) not in attempts:
            return True
        if retry > 0 and (loop, retry - 1) not in attempts:
            return True
    return False


def task_attempts(task, nodes, grouped, gaps, checkpoint):
    attempts = defaultdict(list)
    for index, node_id in enumerate(nodes):
        if index % 500 == 0:
            checkpoint()
        rows = grouped.pop(node_id, [])
        if any(not row["started_time"] for row in rows):
            # 在已知所属任务后按同一键计缺口，避免异常状态与缺失历史各算一次。
            gaps.add((task.pk, node_id))
            rows = [row for row in rows if row["started_time"]]
        if rows and has_attempt_gap(rows, task.engine_ver):
            gaps.add((task.pk, node_id))
        rows.sort(key=lambda row: (row["started_time"], "status" in row, row.get("id", 0)))
        for i, row in enumerate(rows):
            start = row["started_time"]
            end = row["archived_time"]
            status = row.get("status")
            if not end:
                if not task.pipeline_instance.is_revoked:
                    gaps.add((task.pk, node_id))
                    continue
                end = task.pipeline_instance.finish_time
                status = "REVOKED"
            if not end or end < start:
                gaps.add((task.pk, node_id))
                continue
            if not status:
                # 历史表无单独的结果列。同轮重试或跳过前是失败，新一轮重入前已完成。
                following = rows[i + 1] if i + 1 < len(rows) else None
                status = "UNKNOWN" if not following else ("FAILED" if following["loop"] == row["loop"] else "FINISHED")
            key = f"{task.id}:{node_id}:{row.get('id', 'current')}"
            # 最后一次执行直接复用定义，避免每个节点同时保留两份属性字典。
            attrs = nodes[node_id] if i == len(rows) - 1 else nodes[node_id].copy()
            attrs.update(
                {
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
            )
            attempts[node_id].append(Attempt(key, start, end, attrs))
    return attempts


def collect_attempts(root, completeness=None, policy=None, checkpoint=None):
    """仅对有缺失证据的节点计数，不能将未走到的条件分支视为数据丢失。"""
    checkpoint = checkpoint or (lambda: None)
    policy = policy or classification_policy()
    policy = {**policy, "manual": set(policy["manual"]), "agent": set(policy["agent"])}
    tasks = {root.id: root}
    relations = dict(
        TaskFlowRelation.objects.filter(root_task_id=root.id)
        .order_by("task_id")
        .values_list("task_id", "parent_task_id")
    )
    checkpoint()
    callbacks = {}
    for ids in batches(relations):
        children = (
            TaskFlowInstance.objects.filter(
                pk__in=ids,
                project_id=root.project_id,
                is_child_taskflow=True,
                pipeline_instance__is_expired=False,
                pipeline_instance__execution_snapshot__data__isnull=False,
            )
            .select_related("pipeline_instance__execution_snapshot")
            .order_by("pk")
        )
        tasks.update((child.id, child) for child in children if child.pipeline_instance_id)
        for pk, info in TaskCallBackRecord.objects.filter(task_id__in=ids, url="").values_list("task_id", "extra_info"):
            try:
                callback = json.loads(info)
                if isinstance(callback, dict):
                    callbacks[pk] = callback
            except (TypeError, ValueError):
                continue

        checkpoint()

    missing_children = relations.keys() - tasks.keys()
    missing_nodes = set()
    nodes_by_task = {}
    paths = {}
    for pk, task in tasks.items():
        instance = task.pipeline_instance
        if instance.is_expired or not instance.execution_snapshot_id:
            missing_children.add(pk)
            continue
        try:
            snapshot = instance._meta.get_field("execution_snapshot")
            release = pk != root.pk or not snapshot.is_cached(instance)
            nodes_by_task[pk] = dict(definitions(instance.execution_data, policy))
            paths[pk] = list(exclusive_paths(instance.execution_data))
            # 执行快照含完整插件参数，后续只需节点定义和状态。
            if release:
                snapshot.delete_cached_value(instance)
        except (KeyError, TypeError, ValueError, AttributeError):
            if pk == root.pk:
                raise
            missing_children.add(pk)
        checkpoint()
    grouped = defaultdict(list)
    rows = execution_rows({pk: tasks[pk] for pk in nodes_by_task}, nodes_by_task, checkpoint)
    for index, row in enumerate(rows):
        if index % 500 == 0:
            checkpoint()
        if row["started_time"] or row["archived_time"]:
            grouped[row["node_id"]].append(row)
    executions = {}
    unknown_nodes = unvisited = 0
    empty_root = False
    for pk in list(nodes_by_task):
        definitions_for_task = nodes_by_task.pop(pk)
        executions[pk] = task_attempts(tasks[pk], definitions_for_task, grouped, missing_nodes, checkpoint)
        skipped = unvisited_nodes(paths.pop(pk), definitions_for_task, executions[pk])
        unvisited += len(skipped)
        unknown_nodes += len(definitions_for_task) - len(executions[pk]) - len(skipped)
        if definitions_for_task and not executions[pk] and tasks[pk].pipeline_instance.is_finished:
            if pk != root.pk:
                missing_children.add(pk)
            else:
                empty_root = True

    # 每个容器只建立一次有序索引。一次执行的同一节点不会同时处于两个循环。
    starts, versions = {}, {}
    expected_children, linked_children = set(), set()
    processed = 0
    for pk, nodes in executions.items():
        depth, ancestor = 0, pk
        while ancestor in relations:
            depth += 1
            if depth > len(relations):
                raise ValueError("Invalid task relation cycle")
            ancestor = relations[ancestor]
        for attempts in nodes.values():
            for item in attempts:
                processed += 1
                if processed % 500 == 0:
                    checkpoint()
                item.attrs["node.subprocess_depth"] += depth
                item.attrs["async_task.is_child"] = pk != root.id
                if pk != root.id:
                    item.attrs["async_task.parent_task_id"] = relations[pk]
                if (
                    item.attrs.get("plugin.code") == "subprocess_plugin"
                    and item.attrs.get("plugin.type") == "builtin"
                    and item.attrs["node.status"] == "FINISHED"
                    and not item.attrs["node.skipped"]
                    and not item.attrs["node.error_ignored"]
                ):
                    expected_children.add(item.key)
                parent_id = item.attrs["node.parent_id"]
                parent = None
                owner = pk
                if parent_id:
                    key = (pk, parent_id)
                    candidates = nodes.get(parent_id, ())
                    if key not in starts:
                        starts[key] = [p.start for p in candidates]
                    index = bisect_right(starts[key], item.start) - 1
                    if index >= 0 and candidates[index].end >= item.end:
                        parent = candidates[index]
                elif pk in relations:
                    callback = callbacks.get(pk, {})
                    parent_id = callback.get("node_id")
                    item.attrs["node.parent_id"] = parent_id
                    # 独立子任务的回调引用父任务节点。缺少回调时只能按子任务记录缺口。
                    if parent_id:
                        owner = relations[pk]
                    key = (owner, parent_id)
                    if key not in versions:
                        candidates = executions.get(owner, {}).get(parent_id, ())
                        versions[key] = {p.attrs["node.version"]: p for p in candidates if p.attrs["node.version"]}
                    parent = versions[key].get(callback.get("node_version"))
                    if parent:
                        linked_children.add(parent.key)
                if parent:
                    item.parent = parent.key
                elif parent_id or pk in relations:
                    missing_nodes.add((owner, parent_id))
                yield item

    if completeness is not None:
        # 子任务回调可能已定位到缺失的父节点，最后再为没有任何线索的空根任务兜底。
        if empty_root and not any(pk == root.pk for pk, _ in missing_nodes):
            missing_nodes.add((root.pk, None))
        # 丢失的子任务可能就是缺少匹配的那次调用，取可证实的下限，避免重复计数。
        missing_count = max(len(missing_children), len(expected_children - linked_children))
        quality = "incomplete" if missing_count or missing_nodes else "unknown" if unknown_nodes else "complete"
        completeness.update(
            {
                "async_task.data_complete": quality == "complete",
                "async_task.data_completeness": quality,
                "async_task.unknown_node_count": unknown_nodes,
                "async_task.unvisited_node_count": unvisited,
                "async_task.missing_child_count": missing_count,
                "async_task.missing_node_count": len(missing_nodes),
            }
        )
