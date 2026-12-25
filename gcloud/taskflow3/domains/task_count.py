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
import re
import time
from uuid import uuid4

from django.conf import settings
from django.db import connections
from django.db.utils import DatabaseError
from redis.exceptions import RedisError
from rediscluster.exceptions import ClusterDownException, RedisClusterError, RedisClusterException

from gcloud.constants import TaskCreateMethod

logger = logging.getLogger("root")
METHODS = tuple(
    m.value for m in (TaskCreateMethod.APP, TaskCreateMethod.API, TaskCreateMethod.PERIODIC, TaskCreateMethod.CLOCKED)
)
PARAMS = {"project__id", "is_child_taskflow", "limit", "offset", "create_method", "count_mode"}
REDIS_ERRORS = (RedisError, RedisClusterException, RedisClusterError, ClusterDownException)
CACHE_TTL = 5 * 60
FALLBACK_TTL = 30
WAIT_SECONDS = 10
# 同一个 key 先保存计算者标记，再原子替换为统计结果。锁过期后不能回写旧结果。
PUBLISH = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('set', KEYS[1], ARGV[2], 'EX', ARGV[3])
end
return 0
"""


def use_task_tabs(request):
    params = request.query_params
    return (
        re.fullmatch(r"[1-9][0-9]*", params.get("project__id", "")) is not None
        and params.get("is_child_taskflow") == "false"
        and params.get("create_method", "") in ("",) + METHODS
        and set(params) <= PARAMS
        and all(len(values) == 1 for _, values in params.lists())
        and params.get("count_mode") in ("preview", "total")
    )


def _key(user, project_id, days):
    scope = [getattr(user, "tenant_id", None), str(project_id), days]
    return "bksops:task_tabs:v3:" + hashlib.sha256(json.dumps(scope).encode()).hexdigest()


def preview_task_count(queryset, limit):
    """只探测前五页，额外一条仅用于区分刚好五页和还有下一页。"""
    boundary = 5 * min(limit, 100)
    ids = queryset.order_by("-id").values_list("id", flat=True)[: boundary + 1]
    db = connections[queryset.db]
    if db.vendor == "mysql":
        # 按任务 ID 倒序驱动关联，避免从流程实例表开始扫描再排序。
        sql, args = ids.query.get_compiler(using=queryset.db).as_sql()
        sql = sql.replace(" INNER JOIN ", " STRAIGHT_JOIN ")
        with db.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM ({}) matched".format(sql), args)
            size = cursor.fetchone()[0]
    else:
        size = len(ids)
    return {"minimum": size} if size > boundary else {"count": size}


def _aggregate(queryset):
    # 子查询只选任务 ID，让 MySQL 可以先走覆盖索引并过滤流程实例，最后按主键取创建方式。
    # 全部任务包括轻应用、移动端、MCP 等没有独立标签的任务。
    db = connections[queryset.db]
    ids = queryset.order_by().values("id")
    sql, args = ids.query.get_compiler(using=queryset.db).as_sql()
    table = db.ops.quote_name(queryset.model._meta.db_table)
    columns = ", ".join(["COUNT(CASE WHEN b.create_method = %s THEN 1 END)"] * len(METHODS))
    statement = (
        f"SELECT /*+ MAX_EXECUTION_TIME(8000) */ COUNT(*), {columns} "
        f"FROM ({sql}) matched JOIN {table} b ON b.id = matched.id"
    )
    with db.cursor() as cursor:
        cursor.execute(statement, METHODS + tuple(args))
        return dict(zip(("",) + METHODS, cursor.fetchone()))


def _lookup_or_claim(redis, key, token):
    """只有成功占位的请求执行聚合，其他请求复用结果，等待超时则回退。"""
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        raw = redis.get(key)
        if raw is None:
            if redis.set(key, token, nx=True, ex=WAIT_SECONDS):
                return True, None
        else:
            value = raw.decode() if isinstance(raw, bytes) else raw
            if value == "fallback":
                return False, None
            if not value.startswith("pending:"):
                counts = json.loads(value)
                if (
                    not isinstance(counts, dict)
                    or not isinstance(counts.get("expires_at"), (int, float))
                    or not all(type(counts.get(k)) is int and counts[k] >= 0 for k in ("",) + METHODS)
                ):
                    raise ValueError("Invalid task tab counts")
                return False, counts
        if time.monotonic() >= deadline:
            return False, None
        time.sleep(0.1)


def count_task_tabs(request, queryset, days):
    """queryset 已包含项目、主任务、删除、过期和时间条件，不包含创建方式。"""
    params = request.query_params
    method = params.get("create_method", "")

    def original_count():
        return {"count": (queryset.filter(create_method=method) if method else queryset).count()}

    redis = getattr(settings, "redis_inst", None)
    if redis is None or connections[queryset.db].vendor != "mysql":
        return original_count()

    key = _key(request.user, params["project__id"], days)
    token = "pending:" + uuid4().hex
    try:
        owner, counts = _lookup_or_claim(redis, key, token)
    except REDIS_ERRORS + (ValueError, TypeError):
        logger.warning("Task tab cache unavailable", exc_info=True)
        return original_count()

    if owner:
        try:
            counts = _aggregate(queryset)
        except DatabaseError:
            logger.warning("Task tab aggregation failed", exc_info=True)
        # 慢查询超时后让等待者立即走原统计，短时间内不再重复尝试聚合。
        if counts is not None:
            counts = dict(counts, expires_at=time.time() + CACHE_TTL)
        payload = json.dumps(counts) if counts is not None else "fallback"
        try:
            redis.eval(PUBLISH, 1, key, token, payload, CACHE_TTL if counts is not None else FALLBACK_TTL)
        except REDIS_ERRORS:
            logger.warning("Failed to publish task tab counts", exc_info=True)
    if counts is None:
        return original_count()
    # 前端只复用 Redis 剩余有效期，翻页不续期。
    remaining = max(0, min(CACHE_TTL, counts.get("expires_at", 0) - time.time()))
    return {"count": counts[method], "cache_ttl_ms": int(remaining * 1000)}
