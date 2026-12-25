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
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.db.utils import OperationalError
from django.http import QueryDict
from django.test import SimpleTestCase
from fakeredis import FakeRedis
from redis.exceptions import RedisError

from gcloud.taskflow3.celery.tasks import refresh_task_tab_counts
from gcloud.taskflow3.domains import task_count as tabs


class TaskCountTest(SimpleTestCase):
    def setUp(self):
        self.redis = FakeRedis()
        self.user = SimpleNamespace(username="user", tenant_id="tenant")
        self.queryset = Mock(db="default")
        self.queryset.count.return_value = 11
        self.queryset.filter.return_value.count.return_value = 3
        self.values = {"": 10, "app": 2, "api": 7, "periodic": 0, "clocked": 0}
        self.redis.eval = Mock(side_effect=self.publish)
        self.redis_settings = self.settings(redis_inst=self.redis)
        self.redis_settings.enable()
        self.addCleanup(self.redis_settings.disable)
        for name, value in [
            ("connections", {"default": SimpleNamespace(vendor="mysql")}),
            ("_aggregate", Mock(return_value=self.values)),
        ]:
            mock = patch.object(tabs, name, value)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)

    def publish(self, script, numkeys, key, token, payload, ttl):
        if self.redis.get(key) == token.encode():
            return self.redis.set(key, payload, ex=ttl)

    def request(self, extra="", project="1"):
        params = QueryDict("project__id={}&is_child_taskflow=false{}".format(project, extra))
        return SimpleNamespace(query_params=params, user=self.user)

    def count(self, extra="", project="1", days=180):
        return tabs.count_task_tabs(self.request(extra, project), self.queryset, days)

    def test_guard(self):
        self.assertTrue(tabs.use_task_tabs(self.request("&create_method=app&offset=0&limit=15")))
        self.assertTrue(tabs.use_task_tabs(self.request(project="1234567")))
        for project in ("", "invalid", "01", "-1"):
            self.assertFalse(tabs.use_task_tabs(self.request(project=project)))
        self.assertFalse(tabs.use_task_tabs(SimpleNamespace(query_params=QueryDict("is_child_taskflow=false"))))
        for extra in [
            "&id=3",
            "&user_type=user&creator_or_executor=user",
            "&task_instance_status=failed",
            "&create_method=mobile",
            "&project__id=1",
            "&create_method=app&create_method=api",
            "&is_child_taskflow=true",
        ]:
            self.assertFalse(tabs.use_task_tabs(self.request(extra)))
        with self.settings(redis_inst=None):
            self.assertFalse(tabs.use_task_tabs(self.request()))

    def test_share_across_users_tabs_and_pages_within_tenant(self):
        del self.user.tenant_id
        self.assertEqual(self.count("&create_method=app"), 2)
        self.assertEqual(self.count("&offset=15&limit=30"), 10)
        self.assertEqual(self.count("&create_method=clocked"), 0)
        self._aggregate.assert_called_once()
        (key,) = self.redis.keys()
        self.assertIn(self.redis.ttl(key), [299, 300])
        self.redis.delete(key)
        self.count()
        self.user.tenant_id = "other"
        self.count()
        self.user.username = "other"
        self.count()
        self.assertEqual(self._aggregate.call_count, 3)
        self.count(project="2")
        self.count(days=None)
        self.assertEqual(self._aggregate.call_count, 5)

    def test_waiter_reuses_result(self):
        with patch.object(self.redis, "get", side_effect=[b"pending:leader", json.dumps(self.values)]):
            self.assertEqual(self.count("&create_method=api"), 7)
        self._aggregate.assert_not_called()

    def test_wait_timeout_and_redis_failure_preserve_method(self):
        with patch.object(tabs, "WAIT_SECONDS", 0), patch.object(self.redis, "get", return_value=b"pending:x"):
            self.assertEqual(self.count("&create_method=app"), 3)
        with patch.object(self.redis, "get", side_effect=RedisError), self.assertLogs("root", "WARNING"):
            self.assertEqual(self.count("&create_method=api"), 3)
        self.queryset.filter.assert_called_with(create_method="api")
        self._aggregate.assert_not_called()

    def test_publish_failure_uses_computed_result(self):
        self.redis.eval.side_effect = RedisError
        with self.assertLogs("root", "WARNING"):
            self.assertEqual(self.count(), 10)
        self.queryset.count.assert_not_called()

    def test_slow_query_falls_back_and_releases_waiters(self):
        self._aggregate.side_effect = OperationalError("timeout")
        with self.assertLogs("root", "WARNING"):
            self.assertEqual(self.count(), 11)
        self.assertEqual(self.count("&create_method=app"), 3)
        (key,) = self.redis.keys()
        self.assertIn(self.redis.ttl(key), [29, 30])
        self._aggregate.assert_called_once()

    def test_invalidation_on_commit_prevents_stale_publish(self):
        def aggregate(queryset):
            with patch.object(tabs.transaction, "on_commit") as callback:
                tabs.invalidate_task_tabs(self.user, 1)
                self.assertTrue(self.redis.keys())
                callback.call_args[0][0]()
            return self.values

        self._aggregate.side_effect = aggregate
        self.assertEqual(self.count(), 10)
        self.assertFalse(self.redis.keys())

    def test_concurrent_tab_requests_share_one_query(self):
        started, waited = Event(), Event()
        read = self.redis.get

        def aggregate(queryset):
            started.set()
            self.assertTrue(waited.wait(3))
            return self.values

        def get(key):
            value = read(key)
            if value and value.startswith(b"pending:"):
                waited.set()
            return value

        self._aggregate.side_effect = aggregate
        with patch.object(self.redis, "get", side_effect=get), ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.count)
            self.assertTrue(started.wait(3))
            second = pool.submit(self.count, "&create_method=api")
            self.assertEqual((first.result(), second.result()), (10, 7))
        self._aggregate.assert_called_once()

    def test_bad_cache_does_not_leak_invalid_count(self):
        with patch.object(self.redis, "get", return_value=b'{"app": -1}'), self.assertLogs("root", "WARNING"):
            self.assertEqual(self.count("&create_method=app"), 3)

    def test_cache_expires_five_minutes_after_publish(self):
        with patch("time.time", return_value=1700000000) as clock:
            self.assertEqual(self.count(project="123"), 10)
            clock.return_value += 299
            self.assertEqual(self.count("&create_method=app", project="123"), 2)
            self._aggregate.assert_called_once()
            self._aggregate.return_value = dict(self.values, app=3)
            clock.return_value += 2
            self.assertEqual(self.count("&create_method=app", project="123"), 3)
            self.assertEqual(self._aggregate.call_count, 2)

    def test_invalidate_only_current_project_and_both_date_scopes(self):
        self.count(project="123")
        self.count(project="123", days=None)
        self.count(project="456")
        with patch.object(tabs.transaction, "on_commit", side_effect=lambda callback: callback()):
            tabs.invalidate_task_tabs(SimpleNamespace(username="another", tenant_id="tenant"), 123)
        self.count(project="456")
        self.assertEqual(self._aggregate.call_count, 3)
        self.count(project="123")
        self.count(project="123", days=None)
        self.assertEqual(self._aggregate.call_count, 5)

    def change(self, method="api"):
        with patch.object(tabs.transaction, "on_commit", side_effect=lambda callback: callback()):
            tabs.mark_task_tabs_changed(1, method)

    def test_writes_coalesce_and_refresh_only_after_read(self):
        self.assertEqual(self.count("&limit=15"), 10)
        with patch.object(refresh_task_tab_counts, "apply_async") as enqueue:
            for method in ["api", "periodic", "clocked", "mcp"]:
                self.change(method)
            enqueue.assert_not_called()
            self.assertEqual(self.count("&limit=15"), 10)
            self.assertEqual(self.count("&create_method=api&limit=15"), 7)
            enqueue.assert_called_once()
            self._aggregate.assert_called_once()
            self._aggregate.return_value = {"": 14, "app": 2, "api": 8, "periodic": 1, "clocked": 1}
            with patch.object(tabs, "visible_tasks", return_value=Mock()):
                refresh_task_tab_counts.run(*enqueue.call_args[1]["args"])
            self.assertEqual(self.count("&limit=15"), 14)
            self.assertEqual(self.count("&create_method=api&limit=15"), 8)
            self.assertEqual(self._aggregate.call_count, 2)
            enqueue.assert_called_once()

    def test_new_page_supersedes_queued_refresh(self):
        self.count("&limit=15")
        with patch.object(refresh_task_tab_counts, "apply_async") as enqueue:
            self.change()
            self.count("&limit=15")
            for _ in range(5):
                self.change()
            self._aggregate.return_value = {**self.values, "": 16, "api": 13}
            self.assertEqual(self.count("&limit=15"), 16)
            refresh_task_tab_counts.run(*enqueue.call_args[1]["args"])
            self.assertEqual(self._aggregate.call_count, 2)

    def test_cleanup_and_empty_tab_refresh_immediately(self):
        self.assertEqual(self.count("&limit=15&create_method=clocked"), 0)
        self.change("clocked")
        self._aggregate.return_value = dict(self.values, clocked=1)
        self.assertEqual(self.count("&limit=15&create_method=clocked"), 1)
        self.change(None)
        self._aggregate.return_value = self.values
        self.assertEqual(self.count("&limit=15&create_method=clocked"), 0)

    def test_refresh_failure_does_not_hold_old_count_for_five_minutes(self):
        with patch("time.time", return_value=1700000000) as clock:
            self.count("&limit=15")
            self.change()
            with patch.object(refresh_task_tab_counts, "apply_async", side_effect=RuntimeError), self.assertLogs(
                "root", "WARNING"
            ):
                self.assertEqual(self.count("&limit=15"), 10)
            clock.return_value += 16
            self._aggregate.return_value = {**self.values, "": 11}
            self.assertEqual(self.count("&limit=15"), 11)

    def test_stale_worker_cannot_publish_after_delete(self):
        self.count("&limit=15")
        self.change()
        with patch.object(refresh_task_tab_counts, "apply_async") as enqueue:
            self.count("&limit=15")

        def invalidate(qs):
            with patch.object(tabs.transaction, "on_commit", side_effect=lambda callback: callback()):
                tabs.invalidate_task_tabs(self.user, 1)
            return self.values

        self._aggregate.side_effect = invalidate
        with patch.object(tabs, "visible_tasks", return_value=Mock()):
            refresh_task_tab_counts.run(*enqueue.call_args[1]["args"])
        self.assertIsNone(self.redis.get(tabs._key(self.user, 1, 180)))

    def test_redis_failure_does_not_break_create(self):
        with patch.object(self.redis, "pipeline", side_effect=RedisError), self.assertLogs("root", "WARNING"):
            self.change()

    def test_other_tab_writes_and_child_tasks_do_not_force_recount(self):
        from gcloud.taskflow3.signals.handlers import mark_created_task_tabs

        self.count("&limit=15&create_method=clocked")
        child = SimpleNamespace(is_child_taskflow=True)
        mark_created_task_tabs(None, child, created=True)
        self.assertFalse(self.redis.exists(tabs._revision_key(1)))
        self.change("api")
        with patch.object(refresh_task_tab_counts, "apply_async") as enqueue:
            self.assertEqual(self.count("&limit=15&create_method=clocked"), 0)
            enqueue.assert_called_once()
            self._aggregate.assert_called_once()

    def test_revision_expiry_does_not_mask_a_later_write(self):
        self.change()
        self.count("&limit=15")
        self.redis.delete(tabs._revision_key(1))
        self.change()
        self._aggregate.return_value = {**self.values, "": 11}
        self.assertEqual(self.count("&limit=15"), 11)

    def test_write_during_refresh_remains_visible_to_next_request(self):
        self.count("&limit=15")
        self.change()

        def aggregate(qs):
            self.change("clocked")
            return self.values

        with patch.object(refresh_task_tab_counts, "apply_async") as enqueue, patch.object(
            tabs, "visible_tasks", return_value=Mock()
        ):
            self.count("&limit=15")
            self._aggregate.side_effect = aggregate
            refresh_task_tab_counts.run(*enqueue.call_args[1]["args"])
            self._aggregate.side_effect = None
            self._aggregate.return_value = dict(self.values, clocked=1)
            self.assertEqual(self.count("&limit=15&create_method=clocked"), 1)
            self.assertEqual(self._aggregate.call_count, 3)
