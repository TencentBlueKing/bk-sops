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
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.http import QueryDict
from django.test import SimpleTestCase
from fakeredis import FakeRedis
from redis.exceptions import RedisError

from gcloud.taskflow3.domains.task_count import get_task_count


class TaskCountTest(SimpleTestCase):
    def setUp(self):
        self.redis = FakeRedis()
        # FakeRedis 未安装 Lua 扩展，使用本地锁替代 Redis 的解锁脚本。
        self.redis.lock = Mock(return_value=Lock())
        self.user = SimpleNamespace(username="user", tenant_id="tenant")
        self.queryset = Mock()
        self.queryset.count.return_value = 0

    def result(self, params="project__id=1&count_cache=use"):
        request = SimpleNamespace(query_params=QueryDict(params), user=self.user)
        with self.settings(redis_inst=self.redis):
            return get_task_count(request, self.queryset)

    def count(self, params="project__id=1&count_cache=use"):
        return self.result(params)["count"]

    def test_only_cache_hits_report_remaining_lifetime(self):
        self.assertEqual(self.result("project__id=1"), {"count": 0})
        self.assertEqual(self.result(), {"count": 0})
        (key,) = self.redis.keys()
        self.redis.pexpire(key, 4500)
        hit = self.result()
        self.assertEqual(hit["count"], 0)
        self.assertTrue(0 < hit["cache_ttl_ms"] <= 4500)
        self.assertEqual(self.queryset.count.call_count, 2)

    def test_reuse_zero_across_pages_and_refresh(self):
        self.assertEqual(self.count(), 0)
        (key,) = self.redis.keys()
        self.assertIn(self.redis.ttl(key), [29, 30])
        self.queryset.count.return_value = 8
        self.assertEqual(self.count("limit=15&offset=15&project__id=1&count_cache=use"), 0)
        self.assertEqual(self.count("project__id=1&count_cache=refresh"), 8)
        self.assertEqual(self.count(), 8)
        self.redis.delete(key)
        self.assertEqual(self.count(), 8)
        self.assertEqual(self.queryset.count.call_count, 3)

    def test_user_without_tenant_id(self):
        self.user = SimpleNamespace(username="user")
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.count(), 0)
        self.queryset.count.assert_called_once()

    def test_isolation(self):
        self.count()
        self.user.username = "another"
        self.count()
        self.user.tenant_id = "another"
        self.count()
        self.count("project__id=2&count_cache=use")
        self.count("project__id=1&count_cache=use&create_method=app")
        self.count("project__id=1&count_cache=use&is_child_taskflow=false")
        self.assertEqual(self.queryset.count.call_count, 6)

    def test_recheck_after_waiting_for_lock(self):
        with patch.object(self.redis, "get", side_effect=[None, b"1531"]):
            self.assertEqual(self.count(), 1531)
        self.queryset.count.assert_not_called()

    def test_uncached_requests(self):
        for params in [
            "project__id=1",
            "count_cache=use",
            "project__id=1&count_cache=use&task_instance_status=running",
        ]:
            self.count(params)
        self.redis.lock.assert_not_called()
        self.assertEqual(self.queryset.count.call_count, 3)

    def test_cache_failure_does_not_repeat_count(self):
        self.queryset.count.return_value = 10
        for method in ["get", "lock", "set"]:
            with patch.object(self.redis, method, side_effect=RedisError), self.assertLogs("root", "WARNING"):
                self.assertEqual(self.count(), 10)
        self.assertEqual(self.queryset.count.call_count, 3)
