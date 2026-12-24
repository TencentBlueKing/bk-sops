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
from django.db import connections, transaction
from django.db.utils import DatabaseError
from redis.exceptions import RedisError
from rediscluster.exceptions import ClusterDownException, RedisClusterError, RedisClusterException

from gcloud.constants import TaskCreateMethod

logger = logging.getLogger("root")
METHODS = tuple(
    m.value for m in (TaskCreateMethod.APP, TaskCreateMethod.API, TaskCreateMethod.PERIODIC, TaskCreateMethod.CLOCKED)
)
PARAMS = {"project__id", "is_child_taskflow", "limit", "offset", "create_method"}
REDIS_ERRORS = (RedisError, RedisClusterException, RedisClusterError, ClusterDownException)
CACHE_TTL = 5 * 60
FALLBACK_TTL = 30
WAIT_SECONDS = 10
# 同一个 key 先保存计算者标记，再原子替换为统计结果。锁过期或增删后不能回写旧结果。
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
        and getattr(settings, "redis_inst", None) is not None
    )


def _key(user, project_id, days):
    scope = [getattr(user, "tenant_id", None), user.username, str(project_id), days]
    return "bksops:task_tabs:v1:" + hashlib.sha256(json.dumps(scope).encode()).hexdigest()


def invalidate_task_tabs(user, project_id):
    redis = getattr(settings, "redis_inst", None)
    if redis is None or not project_id:
        return

    def clear():
        try:
            for days in (None, settings.TASK_LIST_STATUS_FILTER_DAYS):
                redis.delete(_key(user, project_id, days))
        except REDIS_ERRORS:
            logger.warning("Failed to invalidate task tab counts", exc_info=True)

    transaction.on_commit(clear)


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
                if not isinstance(counts, dict) or not all(
                    type(counts.get(k)) is int and counts[k] >= 0 for k in ("",) + METHODS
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
        return (queryset.filter(create_method=method) if method else queryset).count()

    if connections[queryset.db].vendor != "mysql":
        return original_count()

    redis = settings.redis_inst
    key = _key(request.user, params["project__id"], days)
    token = "pending:" + uuid4().hex
    try:
        owner, counts = _lookup_or_claim(redis, key, token)
    except REDIS_ERRORS + (ValueError,):
        logger.warning("Task tab cache unavailable", exc_info=True)
        return original_count()

    if owner:
        try:
            counts = _aggregate(queryset)
        except DatabaseError:
            logger.warning("Task tab aggregation failed", exc_info=True)
        # 慢查询超时后让等待者立即走原统计，短时间内不再重复尝试聚合。
        payload = json.dumps(counts) if counts is not None else "fallback"
        try:
            redis.eval(PUBLISH, 1, key, token, payload, CACHE_TTL if counts is not None else FALLBACK_TTL)
        except REDIS_ERRORS:
            logger.warning("Failed to publish task tab counts", exc_info=True)
    return counts[method] if counts is not None else original_count()
