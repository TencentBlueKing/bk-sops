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
from collections import Counter

from django.utils.translation import gettext_lazy as _
from pipeline.models import TemplateScheme
from pipeline.utils.uniqid import uniqid


class SchemeImportError(ValueError):
    pass


def scheme_nodes(data):
    try:
        nodes = json.loads(data)
    except (TypeError, ValueError):
        raise SchemeImportError(_("子流程执行方案数据格式错误"))
    if not isinstance(nodes, list) or any(not isinstance(pk, str) for pk in nodes):
        raise SchemeImportError(_("子流程执行方案节点列表无效"))
    return nodes


def _match_nodes(source, target, selected):
    # YAML 重新生成了节点 ID。复用已有流程时只能匹配能唯一确定的节点，不能按位置猜测。
    def signature(node):
        return node["type"], node["name"], node.get("component", {}).get("code"), node.get("optional", True)

    source_keys = {pk: signature(node) for pk, node in source.items()}
    target_keys = {pk: signature(node) for pk, node in target.items()}
    counts = Counter(source_keys.values())
    chosen = Counter(source_keys[pk] for pk in set(selected))
    if counts != Counter(target_keys.values()) or any(counts[key] != n for key, n in chosen.items()):
        raise SchemeImportError(_("无法匹配复用子流程的执行节点，请确认节点名称、类型和可选设置"))
    return [pk for pk, key in target_keys.items() if key in chosen]


def resolve_scheme(template, name, nodes, *, reuse_source=None):
    """普通导入允许创建独立方案，复用已有子流程只查找等价方案，均不修改已有方案。"""
    target = template.data["activities"]
    source = target if reuse_source is None else reuse_source
    if not isinstance(name, str) or not name or len(name) > 64:
        raise SchemeImportError(_("子流程执行方案名称无效"))
    if not isinstance(nodes, list) or any(not isinstance(pk, str) or pk not in source for pk in nodes):
        raise SchemeImportError(_("子流程执行方案引用了不存在的节点"))
    if reuse_source is not None:
        nodes = _match_nodes(source, target, nodes)
    selected = set(nodes)
    existing = {scheme.name: scheme for scheme in TemplateScheme.objects.filter(template=template).order_by("pk")}
    if reuse_source is not None:
        # 必选节点无论方案是否包含都会执行。优先复用同名方案，忽略无关的损坏方案。
        required = {pk for pk, node in target.items() if not node.get("optional", True)}
        for scheme in sorted(existing.values(), key=lambda item: item.name != name):
            try:
                matched = set(scheme_nodes(scheme.data))
            except SchemeImportError:
                continue
            if matched | required == selected | required:
                return scheme.pk
        raise SchemeImportError(_("复用子流程没有匹配的执行方案，请先在目标流程中配置相同的节点选择"))
    candidate = name
    index = 1
    while candidate in existing:
        scheme = existing[candidate]
        try:
            if set(scheme_nodes(scheme.data)) == selected:
                return scheme.pk
        except SchemeImportError:
            pass
        index += 1
        suffix = f" ({index})"
        candidate = name[: 64 - len(suffix)] + suffix
    return TemplateScheme.objects.create(
        template=template, name=candidate, data=json.dumps(nodes), unique_id=uniqid()
    ).pk
