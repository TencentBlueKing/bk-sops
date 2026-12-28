from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from gcloud.core.tasks import send_periodic_task_notify
from gcloud.taskflow3.celery.tasks import prepare_and_start_task


class UpgradeMessagesTest(SimpleTestCase):
    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    @patch("gcloud.taskflow3.celery.tasks.start_trace")
    @patch("gcloud.taskflow3.celery.tasks.TaskFlowInstance.objects.get")
    def test_legacy_task_is_scoped_to_default(self, get_task, trace):
        prepare_and_start_task.run(task_id=1, project_id=2, username="alice")
        get_task.assert_called_once_with(id=1, project_id=2, project__tenant_id="default")
        get_task.return_value.task_action.assert_called_once_with("start", "alice")

    @override_settings(ENABLE_MULTI_TENANT_MODE=False)
    @patch("gcloud.core.tasks.CmsiSender.send")
    def test_legacy_notify_preserves_recipient_and_content(self, send):
        send_periodic_task_notify.run("admin", ["mail"], "alice", "title", "body")
        send.assert_called_once_with("admin", "default", ["mail"], "alice", "title", "body")
        send.reset_mock()
        send_periodic_task_notify.run(
            executor="admin", notify_type=["mail"], receivers="alice", title="title", content="body"
        )
        send.assert_called_once_with("admin", "default", ["mail"], "alice", "title", "body")

    @override_settings(ENABLE_MULTI_TENANT_MODE=True)
    @patch("gcloud.core.tasks.CmsiSender.send")
    @patch("gcloud.taskflow3.celery.tasks.TaskFlowInstance.objects.get")
    def test_multi_tenant_requires_a_tenant(self, get_task, send):
        with self.assertRaises(ValueError):
            prepare_and_start_task.run(1, 2, "alice")
        with self.assertRaises(ValueError):
            send_periodic_task_notify.run("admin", ["mail"], "alice", "title", "body")
        get_task.assert_not_called()
        send.assert_not_called()
        send_periodic_task_notify.run("admin", "tenant-a", ["mail"], "alice", "title", "body")
        send.assert_called_once_with("admin", "tenant-a", ["mail"], "alice", "title", "body")
