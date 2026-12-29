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
from copy import deepcopy

from django.core.exceptions import ObjectDoesNotExist

logger = logging.getLogger("root")


def _valid_config(kind, config):
    if not isinstance(config, dict):
        return False
    if kind == "datatable":
        raw, required = config.get("columns_text"), ("tag_code", "type")
    else:
        # 远程数据源依赖运行时拉取的选项，不能用模板 URL 代替。
        if config.get("datasource") != "0":
            return False
        raw, required = config.get("items_text"), ("text", "value")
    try:
        items = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return False
    return (
        isinstance(items, list)
        and bool(items)
        and all(isinstance(item, dict) and all(field in item for field in required) for item in items)
    )


def restore_missing_meta(tree, owner):
    """仅替换缺少配置的顶层变量。owner 为创建时的 PipelineTemplate 或历史 PipelineInstance。"""
    constants = tree.get("constants") or {}
    missing = {
        key: var
        for key, var in constants.items()
        if isinstance(var, dict)
        and var.get("is_meta")
        and var.get("meta") is None
        and var.get("source_type") == "custom"
        and var.get("custom_type") in ("select", "text_value_select", "datatable")
        and not isinstance(var.get("value"), dict)
    }
    if not missing or owner is None:
        return tree

    try:
        snapshot = owner.snapshot
    except ObjectDoesNotExist:
        snapshot = None
    version = tree.get("template_version")
    if not snapshot or (version and version != snapshot.md5sum):
        logger.warning("Skip meta recovery: missing or mismatched snapshot, variables=%s", len(missing))
        return tree

    originals = snapshot.data.get("constants") if isinstance(snapshot.data, dict) else None
    if not isinstance(originals, dict):
        return tree
    restored = {}
    for key, var in missing.items():
        original = originals.get(key)
        if not isinstance(original, dict) or not original.get("is_meta") or "meta" in original:
            continue
        if original.get("key") != key or var.get("key") != key:
            continue
        if any(original.get(k) != var.get(k) for k in ("source_type", "source_tag", "custom_type", "version")):
            continue
        if _valid_config(var["custom_type"], original.get("value")):
            restored[key] = dict(var, meta=deepcopy(original))

    logger.info("Task meta recovery: missing=%s restored=%s snapshot=%s", len(missing), len(restored), snapshot.pk)
    if not restored:
        return tree
    return dict(tree, constants={**constants, **restored})
