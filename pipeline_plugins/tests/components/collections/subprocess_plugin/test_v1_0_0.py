# -*- coding: utf-8 -*-
from django.test import SimpleTestCase

from pipeline_plugins.components.collections.subprocess_plugin.v1_0_0 import SubprocessPluginService


class SubprocessPluginServiceTestCase(SimpleTestCase):
    def test_callback_lock_retryable_only_for_success_callback(self):
        service = SubprocessPluginService()

        self.assertFalse(service.callback_lock_retryable(None))
        self.assertFalse(service.callback_lock_retryable({}))
        self.assertFalse(service.callback_lock_retryable({"task_success": False}))
        self.assertFalse(service.callback_lock_retryable({"task_success": False, "task_id": 1}))
        self.assertTrue(service.callback_lock_retryable({"task_success": True}))

    def test_callback_lock_retry_requires_complete_failure_source(self):
        service = SubprocessPluginService()
        event = {"task_id": 1, "event_id": "revoked:1:"}
        self.assertTrue(service.callback_lock_retryable({**event, "task_success": False}))
        self.assertFalse(service.callback_lock_retryable({"event_id": event["event_id"], "task_success": False}))
        self.assertFalse(service.callback_lock_retryable({**event, "task_success": False, "event_id": ""}))
        self.assertFalse(service.callback_lock_retryable(event))
        self.assertFalse(service.callback_lock_retryable({**event, "task_success": "false"}))
