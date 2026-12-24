from unittest import mock
from unittest.mock import MagicMock

from django.test import TestCase

from gcloud.taskflow3.domains.dispatchers.task import TaskCommandDispatcher


class GetTaskStatusCreatedIsolationTestCase(TestCase):
    def test_v2_not_started_returns_isolated_created_status_copy(self):
        pipeline_instance = MagicMock()
        pipeline_instance.is_expired = False
        pipeline_instance.is_started = False

        dispatcher = TaskCommandDispatcher(
            engine_ver=2, taskflow_id=1, pipeline_instance=pipeline_instance, project_id=1
        )
        first_result = dispatcher.get_task_status()
        first_result["data"]["name"] = "task_a"
        first_result["data"]["children"]["node_a"] = {"state": "CREATED"}

        second_result = dispatcher.get_task_status()
        self.assertNotIn("name", second_result["data"])
        self.assertEqual(second_result["data"]["children"], {})
        self.assertNotIn("name", TaskCommandDispatcher.CREATED_STATUS)
        self.assertEqual(TaskCommandDispatcher.CREATED_STATUS["children"], {})

    def test_v1_not_started_returns_isolated_created_status_copy(self):
        pipeline_instance = MagicMock()
        pipeline_instance.is_expired = False
        pipeline_instance.is_started = False

        dispatcher = TaskCommandDispatcher(
            engine_ver=1, taskflow_id=1, pipeline_instance=pipeline_instance, project_id=1
        )
        first_result = dispatcher.get_task_status()
        first_result["data"]["name"] = "task_v1"
        first_result["data"].pop("children", None)

        second_result = dispatcher.get_task_status()
        self.assertNotIn("name", second_result["data"])
        self.assertEqual(second_result["data"]["children"], {})
        self.assertIn("children", TaskCommandDispatcher.CREATED_STATUS)

    def test_v2_empty_pipeline_states_returns_isolated_created_status_copy(self):
        pipeline_instance = MagicMock()
        pipeline_instance.is_expired = False
        pipeline_instance.is_started = True
        pipeline_instance.instance_id = "root_1"

        empty_states_result = MagicMock()
        empty_states_result.__bool__.return_value = True
        empty_states_result.data = {}

        with mock.patch(
            "gcloud.taskflow3.domains.dispatchers.task.bamboo_engine_api.get_pipeline_states",
            return_value=empty_states_result,
        ):
            dispatcher = TaskCommandDispatcher(
                engine_ver=2, taskflow_id=1, pipeline_instance=pipeline_instance, project_id=1
            )
            first_result = dispatcher.get_task_status()
            first_result["data"]["name"] = "task_empty_states"

            second_result = dispatcher.get_task_status()

        self.assertNotIn("name", second_result["data"])
        self.assertEqual(second_result["data"]["children"], {})
        self.assertNotIn("name", TaskCommandDispatcher.CREATED_STATUS)

    def test_v2_unexecuted_subprocess_with_new_status_returns_isolated_created_status(self):
        pipeline_instance = MagicMock()
        pipeline_instance.is_expired = False
        pipeline_instance.is_started = True
        pipeline_instance.instance_id = "root_1"
        type(pipeline_instance).execution_data = mock.PropertyMock(side_effect=AssertionError("should not read"))

        states_result = MagicMock()
        states_result.__bool__.return_value = True
        states_result.data = {"root_1": {"id": "root_1", "state": "RUNNING", "children": {}}}

        with mock.patch(
            "gcloud.taskflow3.domains.dispatchers.task.bamboo_engine_api.get_pipeline_states",
            return_value=states_result,
        ):
            dispatcher = TaskCommandDispatcher(
                engine_ver=2, taskflow_id=1, pipeline_instance=pipeline_instance, project_id=1
            )
            first_result = dispatcher.get_task_status(subprocess_id="sub_missing", with_new_status=True)
            first_result["data"]["name"] = "sub_task"
            second_result = dispatcher.get_task_status(subprocess_id="sub_missing", with_new_status=True)

        self.assertTrue(first_result["result"])
        self.assertEqual(second_result["data"]["state"], "CREATED")
        self.assertNotIn("name", second_result["data"])
        self.assertEqual(second_result["data"]["children"], {})
        self.assertNotIn("name", TaskCommandDispatcher.CREATED_STATUS)
        self.assertEqual(TaskCommandDispatcher.CREATED_STATUS["children"], {})
