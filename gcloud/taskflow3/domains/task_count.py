# -*- coding: utf-8 -*-
"""
Tencent is pleased to support the open source community by making 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community
Edition) available.
Copyright (C) 2017-2022 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at
http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
import hashlib
import json
import logging

from django.conf import settings
from redis.exceptions import RedisError

logger = logging.getLogger("root")

COUNT_TTL = 30
# 仅任务记录页的常规标签使用短缓存。新增筛选条件默认实时查询。
CACHE_PARAMS = {"project__id", "create_method", "is_child_taskflow", "limit", "offset", "count_cache"}


def _cached_result(redis, key, value):
    # 只向启用了缓存的调用方返回剩余有效期，避免前端从命中时刻再缓存完整的 30 秒。
    return {"count": int(value), "cache_ttl_ms": max(0, redis.pttl(key))}


def get_task_count(request, queryset):
    params = request.query_params
    mode = params.get("count_cache")
    redis = getattr(settings, "redis_inst", None)
    if redis is None or mode not in ("use", "refresh") or not params.get("project__id") or set(params) - CACHE_PARAMS:
        return {"count": queryset.count()}

    filters = {k: values for k, values in params.lists() if k not in {"limit", "offset", "count_cache"}}
    scope = [getattr(request.user, "tenant_id", None), request.user.username, filters]
    digest = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    key = f"bksops:task_count:v1:{digest}"
    count = None
    try:
        if mode == "use":
            cached = redis.get(key)
            if cached is not None:
                return _cached_result(redis, key, cached)

        # 同一筛选条件只让一个请求统计。删除后也在锁内刷新，避免先前的慢查询覆盖新值。
        with redis.lock(f"{key}:lock", timeout=30, blocking_timeout=6):
            if mode == "use":
                cached = redis.get(key)
                if cached is not None:
                    return _cached_result(redis, key, cached)
            count = queryset.count()
            redis.set(key, count, ex=COUNT_TTL)
    except RedisError:
        # 缓存不可用或锁超时仍返回精确总数，写入/解锁失败不重复执行慢查询。
        logger.warning("Task count cache unavailable", exc_info=True)
        if count is None:
            return {"count": queryset.count()}
    return {"count": count}
