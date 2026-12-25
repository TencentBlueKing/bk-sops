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
from datetime import datetime, timedelta
from uuid import uuid4

from django.conf import settings
from django.db import connections, transaction
from django.db.models import Value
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
REFRESH_DELAY = 5
# 仅替换仍属于本次计算的值，避免失效、超时或被同步请求接管后回写旧结果。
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
    scope = [getattr(user, "tenant_id", None), str(project_id), days]
    return "bksops:task_tabs:v2:" + hashlib.sha256(json.dumps(scope).encode()).hexdigest()


def visible_tasks():
    """列表、同步计数和异步刷新共用的任务范围。"""
    from gcloud.taskflow3.models import TaskFlowInstance

    return TaskFlowInstance.objects.filter(
        pipeline_instance__isnull=False, is_deleted=Value(0), pipeline_instance__is_expired=False
    )


def _revision_key(project_id):
    # 后台写入没有请求用户。项目主键对应的变更标记不存计数，实际数据仍按租户隔离。
    return f"bksops:task_tabs:revision:{project_id}"


def mark_task_tabs_changed(project_id, method=None):
    """只记录变更次数，不直接修改总数。清理任务或变更记录过期后重新建立基线。"""
    redis = getattr(settings, "redis_inst", None)
    if redis is None or not project_id:
        return

    def mark():
        try:
            key = _revision_key(project_id)
            # 单次批量发送，兼容不支持事务管道的 Redis Cluster。
            pipe = redis.pipeline(transaction=False)
            if method is None:
                pipe.hset(key, "cleaned", uuid4().hex)
            else:
                pipe.hsetnx(key, "epoch", uuid4().hex)
                pipe.hincrby(key, method if method in METHODS else "other", 1)
            pipe.expire(key, CACHE_TTL + WAIT_SECONDS)
            pipe.execute()
        except REDIS_ERRORS:
            logger.warning("Failed to mark task tab counts", exc_info=True)

    transaction.on_commit(mark)


def _revision(redis, project_id):
    def decode(value):
        return value.decode() if isinstance(value, bytes) else value

    return {decode(k): decode(v) for k, v in redis.hgetall(_revision_key(project_id)).items()}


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


def _publish(redis, key, token, counts, revision):
    payload = json.dumps(dict(counts, revision=revision)) if counts is not None else "fallback"
    redis.eval(PUBLISH, 1, key, token, payload, CACHE_TTL if counts is not None else FALLBACK_TTL)


def refresh_task_tabs(key, project_id, days, token):
    """仅刷新仍归本次任务所有的缓存。查询期间出现的变更由下次读取处理。"""
    redis = settings.redis_inst
    raw = redis.get(key)
    if not raw:
        return
    value = raw.decode() if isinstance(raw, bytes) else raw
    if not value.startswith("{") or json.loads(value).get("refreshing") != token:
        return
    revision = _revision(redis, project_id)
    qs = visible_tasks().filter(project_id=project_id, is_child_taskflow=False)
    if days is not None:
        qs = qs.filter(pipeline_instance__create_time__gte=datetime.now() - timedelta(days=days))
    _publish(redis, key, value, _aggregate(qs), revision)


def _needs_page_check(params, counts, revision):
    # 新增量只用于判断是否可能跨页。多条写入也可能使未满页变成两页。
    previous = counts.get("revision", {})
    if previous.get("cleaned") != revision.get("cleaned") or (
        previous.get("epoch") and previous["epoch"] != revision.get("epoch")
    ):
        return True
    method = params.get("create_method", "")
    limit = int(params.get("limit") or 0)
    fields = (method,) if method else METHODS + ("other",)
    added = sum(int(revision.get(k, 0)) - int(previous.get(k, 0)) for k in fields)
    if limit <= 0:
        return True
    remaining = (-counts[method]) % limit
    return added > remaining


def _enqueue_refresh(key, project_id, days, token):
    try:
        from gcloud.taskflow3.celery.tasks import refresh_task_tab_counts

        refresh_task_tab_counts.apply_async(args=(key, project_id, days, token), countdown=REFRESH_DELAY, retry=False)
    except Exception:
        logger.warning("Failed to enqueue task tab refresh", exc_info=True)


def _lookup_or_claim(redis, key, token, params, days):
    """冷查询只允许一个计算者。后台写入只标记变更，有访问时再合并刷新。"""
    project_id = params["project__id"]
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        raw = redis.get(key)
        if raw is None:
            revision = _revision(redis, project_id)
            if redis.set(key, token, nx=True, ex=WAIT_SECONDS):
                return True, None, revision
            continue

        value = raw.decode() if isinstance(raw, bytes) else raw
        if value == "fallback":
            break
        if value.startswith("pending:"):
            time.sleep(0.1)
            continue
        counts = json.loads(value)
        if (
            not isinstance(counts, dict)
            or not all(type(counts.get(k)) is int and counts[k] >= 0 for k in ("",) + METHODS)
            or not isinstance(counts.get("revision", {}), dict)
        ):
            raise ValueError("Invalid task tab counts")

        revision = _revision(redis, project_id)
        if counts.get("revision", {}) == revision:
            return False, counts, None
        if _needs_page_check(params, counts, revision):
            if redis.eval(PUBLISH, 1, key, value, token, WAIT_SECONDS):
                return True, None, revision
            continue
        if counts.get("refreshing"):
            return False, counts, None

        # 缩短旧值寿命，队列不可用、任务丢失或失败时也会自动恢复同步统计。
        pending = json.dumps(dict(counts, refreshing=token))
        if redis.eval(PUBLISH, 1, key, value, pending, REFRESH_DELAY + WAIT_SECONDS):
            _enqueue_refresh(key, project_id, days, token)
            return False, counts, None
    return False, None, None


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
        owner, counts, revision = _lookup_or_claim(redis, key, token, params, days)
    except REDIS_ERRORS + (ValueError, TypeError):
        logger.warning("Task tab cache unavailable", exc_info=True)
        return original_count()

    if owner:
        try:
            counts = _aggregate(queryset)
        except DatabaseError:
            logger.warning("Task tab aggregation failed", exc_info=True)
        # 慢查询超时后让等待者立即走原统计，短时间内不再重复尝试聚合。
        try:
            _publish(redis, key, token, counts, revision)
        except REDIS_ERRORS:
            logger.warning("Failed to publish task tab counts", exc_info=True)
    return counts[method] if counts is not None else original_count()
