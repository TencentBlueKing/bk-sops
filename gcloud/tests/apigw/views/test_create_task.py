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


import copy

import jsonschema
from pipeline.exceptions import PipelineException

from gcloud import err_code
from gcloud.apigw.schemas import APIGW_CREATE_TASK_PARAMS
from gcloud.apigw.views import create_task
from gcloud.apigw.views.task_node_selector import TaskNodeSelectionValidationError
from gcloud.constants import TaskCreateMethod
from gcloud.taskflow3.models import TaskFlowInstance, TaskFlowInstanceManager
from gcloud.tests.mock import *  # noqa
from gcloud.tests.mock_settings import *  # noqa

from .utils import TEST_USERNAME, APITest

TEST_PROJECT_ID = "123"
TEST_PROJECT_NAME = "biz name"
TEST_BIZ_CC_ID = "123"
TEST_DATA = "data"
TEST_APP_CODE = "app_code"
TEST_TEMPLATE_ID = "1"
TEST_TASKFLOW_ID = "2"
TEST_TASKFLOW_URL = "url"
TEST_TASKFLOW_PIPELINE_TREE = "pipeline_tree"
TEST_PIPELINE_TREE = {
    "activities": {
        "act_1": {
            "id": "act_1",
            "name": "node1",
            "type": "ServiceActivity",
            "optional": False,
            "component": {"code": "demo", "data": {"input": {"value": "${key1}"}}},
        }
    },
    "gateways": {},
    "outputs": [],
    "constants": {"${key1}": {"value": "", "source_type": "custom", "index": 0}},
}


class CreateTaskAPITest(APITest):
    def url(self):
        return "/apigw/create_task/{template_id}/{project_id}/"

    @mock.patch(TASKINSTANCE_CREATE_PIPELINE, MagicMock(return_value=TEST_DATA))
    @mock.patch(
        TASKINSTANCE_CREATE,
        MagicMock(return_value=MockTaskFlowInstance(id=TEST_TASKFLOW_ID)),
    )
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    def test_create_task_uses_proxy_for_business_and_delegated_operator_for_audit(self):
        tmpl = MockTaskTemplate(id=1, pipeline_template=MockPipelineTemplate(id=1, name="pt1"))
        project = MockProject(
            project_id=TEST_PROJECT_ID,
            name=TEST_PROJECT_NAME,
            bk_biz_id=TEST_BIZ_CC_ID,
            from_cmdb=True,
        )

        with mock.patch(PROJECT_GET, MagicMock(return_value=project)):
            with mock.patch(
                TASKTEMPLATE_SELECT_RELATE,
                MagicMock(return_value=MockQuerySet(get_result=tmpl)),
            ):
                with mock.patch(
                    "gcloud.apigw.views.create_task.get_audit_event_kwargs",
                    return_value={
                        "username": "alice",
                        "extend_data": {"proxy_username": "executor"},
                    },
                    create=True,
                ) as get_audit_event_kwargs:
                    with mock.patch("gcloud.apigw.views.create_task.bk_audit_add_event_on_commit") as add_event:
                        response = self.client.post(
                            path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                            data=json.dumps({"name": "name", "constants": {}, "flow_type": "common"}),
                            content_type="application/json",
                            HTTP_BK_APP_CODE=TEST_APP_CODE,
                            HTTP_BK_USERNAME="executor",
                        )

        data = json.loads(response.content)
        self.assertTrue(data["result"], msg=data)
        pipeline_kwargs = TaskFlowInstance.objects.create_pipeline_instance_exclude_task_nodes.call_args[0][1]
        self.assertEqual(pipeline_kwargs["creator"], "executor")
        get_audit_event_kwargs.assert_called_once()
        self.assertEqual(add_event.call_args[1]["username"], "alice")
        self.assertEqual(
            add_event.call_args[1]["extend_data"],
            {"proxy_username": "executor"},
        )

        TaskFlowInstance.objects.create_pipeline_instance_exclude_task_nodes.reset_mock()
        TaskFlowInstance.objects.create.reset_mock()

    def test_completion_callback_policy_on_both_creation_endpoints(self):
        project = MockProject(
            project_id=TEST_PROJECT_ID, name=TEST_PROJECT_NAME, bk_biz_id=TEST_BIZ_CC_ID, from_cmdb=True
        )
        self.enterContext(
            self.settings(
                ENABLE_OUTBOUND_CALLBACK_DOMAINS_CHECK=True,
                ALLOWED_OUTBOUND_CALLBACK_DOMAINS="callback.example.com",
                ALLOW_OUTBOUND_CALLBACK_PRIVATE_IP=False,
            )
        )
        self.enterContext(mock.patch(PROJECT_GET, return_value=project))
        resolve = self.enterContext(mock.patch("gcloud.utils.validate.host_resolves_to_safe_ips"))
        template = MockTaskTemplate(id=1, pipeline_template=MockPipelineTemplate(id=1, name="pt"))
        self.enterContext(mock.patch(TASKTEMPLATE_SELECT_RELATE, return_value=MockQuerySet(get_result=template)))
        self.enterContext(mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE))
        pipeline = self.enterContext(mock.patch(TASKINSTANCE_CREATE_PIPELINE, return_value=TEST_DATA))
        create = self.enterContext(
            mock.patch(TASKINSTANCE_CREATE, return_value=MockTaskFlowInstance(id=TEST_TASKFLOW_ID))
        )
        record = self.enterContext(mock.patch("gcloud.taskflow3.models.TaskCallBackRecord.objects.create"))
        start = self.enterContext(mock.patch(APIGW_CREATE_AND_START_TASK_PREPARE_AND_START_TASK))
        for endpoint in ("create_task", "create_and_start_task"):
            for url, safe, accepted in (
                ("https://unlisted.invalid/done", True, False),
                ("https://callback.example.com/done", False, False),
                ("https://callback.example.com/done", True, True),
            ):
                with self.subTest(endpoint=endpoint, url=url, safe=safe):
                    resolve.return_value = safe
                    for action in (pipeline, create, record, start):
                        action.reset_mock()
                    response = self.client.post(
                        path=f"/apigw/{endpoint}/{TEST_TEMPLATE_ID}/{TEST_PROJECT_ID}/",
                        data=json.dumps({"name": "test", "constants": {}, "callback_url": url}),
                        content_type="application/json",
                        HTTP_BK_APP_CODE=TEST_APP_CODE,
                    )
                    data = json.loads(response.content)
                    self.assertEqual(data["result"], accepted, data)
                    if accepted:
                        record.assert_called_once_with(task_id=TEST_TASKFLOW_ID, url=url)
                        self.assertEqual(start.apply_async.call_count, int(endpoint == "create_and_start_task"))
                    else:
                        self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code, data)
                        self.assertIn("callback_url", data["message"])
                        pipeline.assert_not_called()
                        create.assert_not_called()
                        record.assert_not_called()
                        start.apply_async.assert_not_called()

    def test_create_task_schema_accepts_template_schemes_id(self):
        jsonschema.validate(
            {"name": "name", "template_schemes_id": ["scheme_1"]},
            APIGW_CREATE_TASK_PARAMS,
        )

        jsonschema.validate(
            {"name": "name", "template_schemes_id": "scheme_1"},
            APIGW_CREATE_TASK_PARAMS,
        )

        jsonschema.validate(
            {"name": "name", "template_schemes_id": [1]},
            APIGW_CREATE_TASK_PARAMS,
        )

        jsonschema.validate(
            {"name": "name", "template_schemes_id": 1},
            APIGW_CREATE_TASK_PARAMS,
        )

    @mock.patch(TASKINSTANCE_CREATE_PIPELINE, MagicMock(return_value=TEST_DATA))
    @mock.patch(
        TASKINSTANCE_CREATE,
        MagicMock(return_value=MockTaskFlowInstance(id=TEST_TASKFLOW_ID)),
    )
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    def test_create_task__success(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")

        tmpl = MockTaskTemplate(id=1, pipeline_template=pt1)
        proj = MockProject(
            project_id=TEST_PROJECT_ID,
            name=TEST_PROJECT_NAME,
            bk_biz_id=TEST_BIZ_CC_ID,
            from_cmdb=True,
        )

        with mock.patch(PROJECT_GET, MagicMock(return_value=proj)):
            with mock.patch(
                TASKTEMPLATE_SELECT_RELATE,
                MagicMock(return_value=MockQuerySet(get_result=tmpl)),
            ):
                assert_data = {
                    "task_id": TEST_TASKFLOW_ID,
                    "task_url": TEST_TASKFLOW_URL,
                    "pipeline_tree": TEST_TASKFLOW_PIPELINE_TREE,
                }
                response = self.client.post(
                    path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                    data=json.dumps(
                        {
                            "name": "name",
                            "constants": {},
                            "exclude_task_nodes_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                            "flow_type": "common",
                        }
                    ),
                    content_type="application/json",
                    HTTP_BK_APP_CODE=TEST_APP_CODE,
                    HTTP_BK_USERNAME=TEST_USERNAME,
                )
                pipeline_tree = tmpl.pipeline_tree
                TaskFlowInstance.objects.create_pipeline_instance_exclude_task_nodes.assert_called_once_with(
                    tmpl,
                    {"name": "name", "creator": TEST_USERNAME, "description": "", "execution_project": proj},
                    {},
                    ["ne584c1e69f53d109f0d99eacc3bd670"],
                    [],
                    pipeline_tree,
                )

                TaskFlowInstance.objects.create.assert_called_once_with(
                    project=proj,
                    category=tmpl.category,
                    pipeline_instance=TEST_DATA,
                    template_id=TEST_TEMPLATE_ID,
                    template_source="project",
                    create_method=TaskCreateMethod.API.value,
                    create_info=TEST_APP_CODE,
                    flow_type="common",
                    current_flow="execute_task",
                    engine_ver=2,
                    extra_info='{"keys_in_constants_parameter":[]}',
                )

                data = json.loads(response.content)

                self.assertTrue(data["result"], msg=data)
                self.assertEqual(data["data"], assert_data)

                TaskFlowInstance.objects.create_pipeline_instance_exclude_task_nodes.reset_mock()
                TaskFlowInstance.objects.create.reset_mock()
                for mcp, method in [(False, TaskCreateMethod.API), (True, TaskCreateMethod.MCP)]:
                    with self.subTest(mcp=mcp), mock.patch("gcloud.apigw.decorators.is_mcp_request", return_value=mcp):
                        response = self.client.post(
                            self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                            data=json.dumps({"name": "name", "constants": {}, "flow_type": "common"}),
                            content_type="application/json",
                            HTTP_BK_APP_CODE=TEST_APP_CODE,
                            HTTP_BK_USERNAME=TEST_USERNAME,
                            HTTP_X_BK_SOPS_COMPACT="true",
                        )
                        self.assertEqual(
                            response.json()["data"], {"task_id": TEST_TASKFLOW_ID, "task_url": TEST_TASKFLOW_URL}
                        )
                        self.assertEqual(TaskFlowInstance.objects.create.call_args[1]["create_method"], method.value)
                TaskFlowInstance.objects.create_pipeline_instance_exclude_task_nodes.reset_mock()
                TaskFlowInstance.objects.create.reset_mock()

            pt1 = MockPipelineTemplate(id=1, name="pt1")

            tmpl = MockCommonTemplate(id=1, pipeline_template=pt1, tenant_id="system")

            with mock.patch(
                COMMONTEMPLATE_TENANT_FILTER,
                MagicMock(return_value=MockQuerySet(get_result=tmpl)),
            ):
                assert_data = {
                    "task_id": TEST_TASKFLOW_ID,
                    "task_url": TEST_TASKFLOW_URL,
                    "pipeline_tree": TEST_TASKFLOW_PIPELINE_TREE,
                }
                response = self.client.post(
                    path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                    data=json.dumps(
                        {
                            "name": "name",
                            "constants": {},
                            "exclude_task_nodes_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                            "template_source": "common",
                            "flow_type": "common",
                        }
                    ),
                    content_type="application/json",
                    HTTP_BK_APP_CODE=TEST_APP_CODE,
                    HTTP_BK_USERNAME=TEST_USERNAME,
                )
                pipeline_tree = tmpl.pipeline_tree
                TaskFlowInstance.objects.create_pipeline_instance_exclude_task_nodes.assert_called_once_with(
                    tmpl,
                    {"name": "name", "creator": TEST_USERNAME, "description": "", "execution_project": proj},
                    {},
                    ["ne584c1e69f53d109f0d99eacc3bd670"],
                    [],
                    pipeline_tree,
                )

                TaskFlowInstance.objects.create.assert_called_once_with(
                    project=proj,
                    category=tmpl.category,
                    pipeline_instance=TEST_DATA,
                    template_id=TEST_TEMPLATE_ID,
                    template_source="common",
                    create_method=TaskCreateMethod.API.value,
                    create_info=TEST_APP_CODE,
                    flow_type="common",
                    current_flow="execute_task",
                    engine_ver=2,
                    extra_info='{"keys_in_constants_parameter":[]}',
                )

                data = json.loads(response.content)

                self.assertTrue(data["result"], msg=data)
                self.assertEqual(data["data"], assert_data)

    @mock.patch(TASKINSTANCE_CREATE_PIPELINE, MagicMock(return_value=TEST_DATA))
    @mock.patch(
        TASKINSTANCE_CREATE,
        MagicMock(return_value=MockTaskFlowInstance(id=TEST_TASKFLOW_ID)),
    )
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_NODE_NAME_HANDLE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock())
    @mock.patch(TASKINSTANCE_CREATE_PIPELINE_INSTANCE, MagicMock(return_value=TEST_DATA))
    def test_create_task__success_with_tree(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")

        tmpl = MockTaskTemplate(id=1, pipeline_template=pt1, pipeline_tree=copy.deepcopy(TEST_PIPELINE_TREE))
        proj = MockProject(
            project_id=TEST_PROJECT_ID,
            name=TEST_PROJECT_NAME,
            bk_biz_id=TEST_BIZ_CC_ID,
            from_cmdb=True,
        )

        with mock.patch(PROJECT_GET, MagicMock(return_value=proj)):
            with mock.patch(
                TASKTEMPLATE_SELECT_RELATE,
                MagicMock(return_value=MockQuerySet(get_result=tmpl)),
            ):
                assert_data = {
                    "task_id": TEST_TASKFLOW_ID,
                    "task_url": TEST_TASKFLOW_URL,
                    "pipeline_tree": copy.deepcopy(TEST_TASKFLOW_PIPELINE_TREE),
                }
                response = self.client.post(
                    path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                    data=json.dumps(
                        {
                            "name": "name",
                            "constants": {"${key1}": "value1", "key2": "value2"},
                            "pipeline_tree": TEST_PIPELINE_TREE,
                            "flow_type": "common",
                        }
                    ),
                    content_type="application/json",
                    HTTP_BK_APP_CODE=TEST_APP_CODE,
                    HTTP_BK_USERNAME=TEST_USERNAME,
                )

                TaskFlowInstance.objects.create_pipeline_instance.assert_called_once_with(
                    template=tmpl,
                    execution_project=proj,
                    name="name",
                    creator=TEST_USERNAME,
                    description="",
                    pipeline_tree={
                        **TEST_PIPELINE_TREE,
                        "constants": {"${key1}": {"value": "value1", "source_type": "custom", "index": 0}},
                    },
                )

                TaskFlowInstance.objects.create.assert_called_once_with(
                    project=proj,
                    category=tmpl.category,
                    pipeline_instance=TEST_DATA,
                    template_id=TEST_TEMPLATE_ID,
                    template_source="project",
                    create_method=TaskCreateMethod.API.value,
                    create_info=TEST_APP_CODE,
                    flow_type="common",
                    current_flow="execute_task",
                    engine_ver=2,
                    extra_info='{"keys_in_constants_parameter":["${key1}","key2"]}',
                )

                data = json.loads(response.content)

                self.assertTrue(data["result"], msg=data)
                self.assertEqual(data["data"], assert_data)

    @mock.patch(TASKINSTANCE_CREATE_PIPELINE, MagicMock(return_value=TEST_DATA))
    @mock.patch(
        TASKINSTANCE_CREATE,
        MagicMock(return_value=MockTaskFlowInstance(id=TEST_TASKFLOW_ID)),
    )
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    def test_create_task__success_with_template_schemes_id(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")
        tmpl = MockTaskTemplate(id=1, pipeline_template=pt1)
        proj = MockProject(
            project_id=TEST_PROJECT_ID,
            name=TEST_PROJECT_NAME,
            bk_biz_id=TEST_BIZ_CC_ID,
            from_cmdb=True,
        )
        resolved_exclude_nodes = ["node_from_scheme"]

        with mock.patch(PROJECT_GET, MagicMock(return_value=proj)):
            with mock.patch(
                TASKTEMPLATE_SELECT_RELATE,
                MagicMock(return_value=MockQuerySet(get_result=tmpl)),
            ):
                with mock.patch.object(
                    create_task,
                    "resolve_exclude_task_nodes_id",
                    MagicMock(return_value=resolved_exclude_nodes),
                    create=True,
                ):
                    response = self.client.post(
                        path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                        data=json.dumps(
                            {
                                "name": "name",
                                "constants": {},
                                "template_schemes_id": ["scheme_1"],
                                "flow_type": "common",
                            }
                        ),
                        content_type="application/json",
                        HTTP_BK_APP_CODE=TEST_APP_CODE,
                        HTTP_BK_USERNAME=TEST_USERNAME,
                    )

                    pipeline_tree = tmpl.pipeline_tree
                    create_task.resolve_exclude_task_nodes_id.assert_called_once()
                    resolver_args, resolver_kwargs = create_task.resolve_exclude_task_nodes_id.call_args
                    self.assertEqual(resolver_args[0], tmpl)
                    self.assertEqual(resolver_args[1], pipeline_tree)
                    self.assertEqual(resolver_args[2]["template_schemes_id"], ["scheme_1"])
                    self.assertEqual(resolver_args[2]["exclude_task_nodes_id"], [])
                    self.assertEqual(resolver_args[2]["execute_task_nodes_id"], [])
                    self.assertEqual(resolver_kwargs, {"support_execute_task_nodes": True})
                    TaskFlowInstance.objects.create_pipeline_instance_exclude_task_nodes.assert_called_once_with(
                        tmpl,
                        {"name": "name", "creator": TEST_USERNAME, "description": "", "execution_project": proj},
                        {},
                        resolved_exclude_nodes,
                        [],
                        pipeline_tree,
                    )

                    data = json.loads(response.content)
                    self.assertTrue(data["result"], msg=data)

                    TaskFlowInstance.objects.create_pipeline_instance_exclude_task_nodes.reset_mock()
                    TaskFlowInstance.objects.create.reset_mock()

    @mock.patch(TASKINSTANCE_CREATE_PIPELINE, MagicMock(return_value=TEST_DATA))
    @mock.patch(
        TASKINSTANCE_CREATE,
        MagicMock(return_value=MockTaskFlowInstance(id=TEST_TASKFLOW_ID)),
    )
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    def test_create_task__success_with_template_schemes_id_string(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")
        tmpl = MockTaskTemplate(id=1, pipeline_template=pt1)
        proj = MockProject(
            project_id=TEST_PROJECT_ID,
            name=TEST_PROJECT_NAME,
            bk_biz_id=TEST_BIZ_CC_ID,
            from_cmdb=True,
        )
        resolved_exclude_nodes = ["node_from_scheme"]

        with mock.patch(PROJECT_GET, MagicMock(return_value=proj)):
            with mock.patch(
                TASKTEMPLATE_SELECT_RELATE,
                MagicMock(return_value=MockQuerySet(get_result=tmpl)),
            ):
                with mock.patch.object(
                    create_task,
                    "resolve_exclude_task_nodes_id",
                    MagicMock(return_value=resolved_exclude_nodes),
                    create=True,
                ):
                    response = self.client.post(
                        path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                        data=json.dumps(
                            {
                                "name": "name",
                                "constants": {},
                                "template_schemes_id": "scheme_1",
                                "flow_type": "common",
                            }
                        ),
                        content_type="application/json",
                        HTTP_BK_APP_CODE=TEST_APP_CODE,
                        HTTP_BK_USERNAME=TEST_USERNAME,
                    )

                    create_task.resolve_exclude_task_nodes_id.assert_called_once()
                    resolver_args, resolver_kwargs = create_task.resolve_exclude_task_nodes_id.call_args
                    self.assertEqual(resolver_args[2]["template_schemes_id"], ["scheme_1"])
                    self.assertEqual(resolver_kwargs, {"support_execute_task_nodes": True})

                    data = json.loads(response.content)
                    self.assertTrue(data["result"], msg=data)

                    TaskFlowInstance.objects.create_pipeline_instance_exclude_task_nodes.reset_mock()
                    TaskFlowInstance.objects.create.reset_mock()

    @mock.patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    @mock.patch(
        TASKINSTANCE_CREATE,
        MagicMock(return_value=MockTaskFlowInstance(id=TEST_TASKFLOW_ID)),
    )
    @mock.patch(TASKINSTANCE_CREATE_PIPELINE_INSTANCE, MagicMock(return_value=TEST_DATA))
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_NODE_NAME_HANDLE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock())
    def test_create_task__reject_pipeline_tree_with_template_schemes_id(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")
        tmpl = MockTaskTemplate(id=1, pipeline_template=pt1)

        with mock.patch(
            TASKTEMPLATE_SELECT_RELATE,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            response = self.client.post(
                path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                data=json.dumps(
                    {
                        "name": "name",
                        "constants": {},
                        "pipeline_tree": TEST_PIPELINE_TREE,
                        "template_schemes_id": ["scheme_1"],
                        "flow_type": "common",
                    }
                ),
                content_type="application/json",
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)

            self.assertFalse(data["result"])
            self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code)
            self.assertIn("template_schemes_id", data["message"])
            create_task.validate_web_pipeline_tree.assert_not_called()
            TaskFlowInstance.objects.create_pipeline_instance.assert_not_called()

            create_task.validate_web_pipeline_tree.reset_mock()
            TaskFlowInstance.objects.create_pipeline_instance.reset_mock()

    @mock.patch(TASKINSTANCE_CREATE_PIPELINE, MagicMock(return_value=TEST_DATA))
    @mock.patch(
        TASKINSTANCE_CREATE,
        MagicMock(return_value=MockTaskFlowInstance(id=TEST_TASKFLOW_ID)),
    )
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    def test_create_task__node_selection_validation_error(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")
        tmpl = MockTaskTemplate(id=1, pipeline_template=pt1)
        proj = MockProject(
            project_id=TEST_PROJECT_ID,
            name=TEST_PROJECT_NAME,
            bk_biz_id=TEST_BIZ_CC_ID,
            from_cmdb=True,
        )

        with mock.patch(PROJECT_GET, MagicMock(return_value=proj)):
            with mock.patch(
                TASKTEMPLATE_SELECT_RELATE,
                MagicMock(return_value=MockQuerySet(get_result=tmpl)),
            ):
                with mock.patch.object(
                    create_task,
                    "resolve_exclude_task_nodes_id",
                    MagicMock(side_effect=TaskNodeSelectionValidationError("invalid node selection")),
                    create=True,
                ):
                    response = self.client.post(
                        path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                        data=json.dumps(
                            {
                                "name": "name",
                                "constants": {},
                                "template_schemes_id": ["scheme_1"],
                                "flow_type": "common",
                            }
                        ),
                        content_type="application/json",
                        HTTP_BK_APP_CODE=TEST_APP_CODE,
                        HTTP_BK_USERNAME=TEST_USERNAME,
                    )

                    data = json.loads(response.content)

                    self.assertFalse(data["result"])
                    self.assertEqual(data["code"], err_code.REQUEST_PARAM_INVALID.code)
                    self.assertEqual(data["message"], "invalid node selection")
                    TaskFlowInstance.objects.create_pipeline_instance_exclude_task_nodes.assert_not_called()

                    TaskFlowInstance.objects.create_pipeline_instance_exclude_task_nodes.reset_mock()
                    TaskFlowInstance.objects.create.reset_mock()

    @mock.patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    @mock.patch(TASKTEMPLATE_SELECT_RELATE, MagicMock(return_value=MockQuerySet()))
    @mock.patch(COMMONTEMPLATE_TENANT_FILTER, MagicMock(return_value=MockQuerySet()))
    @mock.patch(
        APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE,
        MagicMock(side_effect=jsonschema.ValidationError("")),
    )
    def test_create_task__validate_fail(self):
        response = self.client.post(
            path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
            data=json.dumps(
                {
                    "name": "name",
                    "constants": {},
                    "exclude_task_node_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                }
            ),
            content_type="application/json",
            HTTP_BK_APP_CODE=TEST_APP_CODE,
            HTTP_BK_USERNAME=TEST_USERNAME,
        )

        data = json.loads(response.content)

        self.assertFalse(data["result"])
        self.assertTrue("message" in data)

        response = self.client.post(
            path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
            data=json.dumps(
                {
                    "name": "name",
                    "constants": {},
                    "exclude_task_node_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                    "template_source": "common",
                }
            ),
            content_type="application/json",
            HTTP_BK_APP_CODE=TEST_APP_CODE,
            HTTP_BK_USERNAME=TEST_USERNAME,
        )

        data = json.loads(response.content)

        self.assertFalse(data["result"])
        self.assertTrue("message" in data)

    @mock.patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    @mock.patch(TASKTEMPLATE_SELECT_RELATE, MagicMock(return_value=MockQuerySet()))
    @mock.patch(COMMONTEMPLATE_TENANT_FILTER, MagicMock(return_value=MockQuerySet()))
    @mock.patch(TASKINSTANCE_CREATE_PIPELINE, MagicMock(return_value=""))
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    def test_create_task__without_app_code(self):
        response = self.client.post(
            path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
            data=json.dumps(
                {
                    "constants": {},
                    "name": "test",
                    "exclude_task_node_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                }
            ),
            content_type="application/json",
            HTTP_BK_APP_CODE=TEST_APP_CODE,
            HTTP_BK_USERNAME=TEST_USERNAME,
        )

        data = json.loads(response.content)

        self.assertFalse(data["result"])
        self.assertTrue("message" in data)

        response = self.client.post(
            path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
            data=json.dumps(
                {
                    "constants": {},
                    "name": "test",
                    "exclude_task_node_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                    "template_source": "common",
                }
            ),
            content_type="application/json",
            HTTP_BK_APP_CODE=TEST_APP_CODE,
            HTTP_BK_USERNAME=TEST_USERNAME,
        )

        data = json.loads(response.content)

        self.assertFalse(data["result"])
        self.assertTrue("message" in data)

    @mock.patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    @mock.patch(TASKINSTANCE_CREATE_PIPELINE, MagicMock(side_effect=PipelineException()))
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    def test_create_task__create_pipeline_raise(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")

        tmpl = MockTaskTemplate(id=1, pipeline_template=pt1)

        with mock.patch(
            TASKTEMPLATE_SELECT_RELATE,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            response = self.client.post(
                path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                data=json.dumps(
                    {
                        "name": "name",
                        "constants": {},
                        "exclude_task_node_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                    }
                ),
                content_type="application/json",
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)

            self.assertFalse(data["result"])
            self.assertTrue("message" in data)

        pt1 = MockPipelineTemplate(id=1, name="pt1")

        tmpl = MockCommonTemplate(id=1, pipeline_template=pt1, tenant_id="system")

        with mock.patch(
            COMMONTEMPLATE_TENANT_FILTER,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            response = self.client.post(
                path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                data=json.dumps(
                    {
                        "name": "name",
                        "constants": {},
                        "exclude_task_node_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                        "template_source": "common",
                    }
                ),
                content_type="application/json",
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)

            self.assertFalse(data["result"])
            self.assertTrue("message" in data)

    @mock.patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    @mock.patch(TASKINSTANCE_CREATE_PIPELINE, MagicMock(return_value=""))
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    def test_create_task__create_pipeline_fail(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")

        tmpl = MockTaskTemplate(id=1, pipeline_template=pt1)

        with mock.patch(
            TASKTEMPLATE_SELECT_RELATE,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            response = self.client.post(
                path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                data=json.dumps({"name": "name", "constants": {}, "exclude_task_node_id": "exclude_task_node_id"}),
                content_type="application/json",
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)

            self.assertFalse(data["result"])
            self.assertTrue("message" in data)

        pt1 = MockPipelineTemplate(id=1, name="pt1")

        tmpl = MockCommonTemplate(id=1, pipeline_template=pt1, tenant_id="system")

        with mock.patch(
            COMMONTEMPLATE_TENANT_FILTER,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            response = self.client.post(
                path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                data=json.dumps(
                    {
                        "name": "name",
                        "constants": {},
                        "exclude_task_node_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                        "template_source": "common",
                    }
                ),
                content_type="application/json",
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)

            self.assertFalse(data["result"])
            self.assertTrue("message" in data)

    @mock.patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_NODE_NAME_HANDLE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock(side_effect=Exception()))
    def test_create_task__validate_pipeline_tree_error(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")

        tmpl = MockTaskTemplate(id=1, pipeline_template=pt1, pipeline_tree=copy.deepcopy(TEST_PIPELINE_TREE))

        with mock.patch(
            TASKTEMPLATE_SELECT_RELATE,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            response = self.client.post(
                path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                data=json.dumps(
                    {
                        "name": "name",
                        "pipeline_tree": TEST_PIPELINE_TREE,
                        "exclude_task_node_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                    }
                ),
                content_type="application/json",
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)

            self.assertFalse(data["result"])
            self.assertTrue("message" in data)
            self.assertEqual(data["code"], err_code.UNKNOWN_ERROR.code)

            create_task.standardize_pipeline_node_name.assert_called_once_with(TEST_PIPELINE_TREE)
            create_task.validate_web_pipeline_tree.assert_called_once_with(TEST_PIPELINE_TREE)
            create_task.standardize_pipeline_node_name.reset_mock()
            create_task.validate_web_pipeline_tree.reset_mock()

        pt1 = MockPipelineTemplate(id=1, name="pt1")

        tmpl = MockCommonTemplate(
            id=1, pipeline_template=pt1, tenant_id="system", pipeline_tree=copy.deepcopy(TEST_PIPELINE_TREE)
        )

        with mock.patch(
            COMMONTEMPLATE_TENANT_FILTER,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            response = self.client.post(
                path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                data=json.dumps(
                    {
                        "name": "name",
                        "pipeline_tree": TEST_PIPELINE_TREE,
                        "exclude_task_node_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                        "template_source": "common",
                    }
                ),
                content_type="application/json",
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)

            self.assertFalse(data["result"])
            self.assertTrue("message" in data)
            self.assertEqual(data["code"], err_code.UNKNOWN_ERROR.code)

            create_task.standardize_pipeline_node_name.assert_called_once_with(TEST_PIPELINE_TREE)
            create_task.validate_web_pipeline_tree.assert_called_once_with(TEST_PIPELINE_TREE)

    @mock.patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_NODE_NAME_HANDLE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock())
    @mock.patch(
        TASKINSTANCE_CREATE_PIPELINE_INSTANCE,
        MagicMock(side_effect=PipelineException()),
    )
    def test_create_task__create_pipeline_instance_error(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")

        tmpl = MockTaskTemplate(id=1, pipeline_template=pt1, pipeline_tree=copy.deepcopy(TEST_PIPELINE_TREE))

        with mock.patch(
            TASKTEMPLATE_SELECT_RELATE,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            response = self.client.post(
                path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                data=json.dumps(
                    {
                        "name": "name",
                        "pipeline_tree": TEST_PIPELINE_TREE,
                        "exclude_task_node_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                    }
                ),
                content_type="application/json",
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)

            self.assertFalse(data["result"])
            self.assertTrue("message" in data)
            self.assertEqual(data["code"], err_code.UNKNOWN_ERROR.code)

            TaskFlowInstance.objects.create_pipeline_instance.assert_called_once_with(
                template=tmpl,
                execution_project=mock.ANY,
                name="name",
                creator=TEST_USERNAME,
                description="",
                pipeline_tree=TEST_PIPELINE_TREE,
            )
            TaskFlowInstance.objects.create_pipeline_instance.reset_mock()

        pt1 = MockPipelineTemplate(id=1, name="pt1")

        tmpl = MockCommonTemplate(
            id=1, pipeline_template=pt1, tenant_id="system", pipeline_tree=copy.deepcopy(TEST_PIPELINE_TREE)
        )

        with mock.patch(
            COMMONTEMPLATE_TENANT_FILTER,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            response = self.client.post(
                path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                data=json.dumps(
                    {
                        "name": "name",
                        "pipeline_tree": TEST_PIPELINE_TREE,
                        "exclude_task_node_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                        "template_source": "common",
                    }
                ),
                content_type="application/json",
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)

            self.assertFalse(data["result"])
            self.assertTrue("message" in data)
            self.assertEqual(data["code"], err_code.UNKNOWN_ERROR.code)

            TaskFlowInstance.objects.create_pipeline_instance.assert_called_once_with(
                template=tmpl,
                execution_project=mock.ANY,
                name="name",
                creator=TEST_USERNAME,
                description="",
                pipeline_tree=TEST_PIPELINE_TREE,
            )

    @mock.patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_NODE_NAME_HANDLE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock())
    @mock.patch(
        TASKINSTANCE_CREATE_PIPELINE_INSTANCE,
        MagicMock(side_effect=PipelineException()),
    )
    def test_create_task_success_with_execute_task_nodes(self):
        pt1 = MockPipelineTemplate(id=1, name="pt1")

        tmpl = MockTaskTemplate(id=1, pipeline_template=pt1, pipeline_tree=copy.deepcopy(TEST_PIPELINE_TREE))

        with mock.patch(
            TASKTEMPLATE_SELECT_RELATE,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            response = self.client.post(
                path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                data=json.dumps(
                    {
                        "name": "name",
                        "pipeline_tree": TEST_PIPELINE_TREE,
                        "exclude_task_node_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                        "execute_task_nodes_id": ["node8c2af510c04b898e1f9ac8296296"],
                    }
                ),
                content_type="application/json",
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)

            self.assertFalse(data["result"])
            self.assertTrue("message" in data)
            self.assertEqual(data["code"], err_code.UNKNOWN_ERROR.code)

            TaskFlowInstance.objects.create_pipeline_instance.assert_called_once_with(
                template=tmpl,
                execution_project=mock.ANY,
                name="name",
                creator=TEST_USERNAME,
                description="",
                pipeline_tree=TEST_PIPELINE_TREE,
            )
            TaskFlowInstance.objects.create_pipeline_instance.reset_mock()

        pt1 = MockPipelineTemplate(id=1, name="pt1")

        tmpl = MockCommonTemplate(
            id=1, pipeline_template=pt1, tenant_id="system", pipeline_tree=copy.deepcopy(TEST_PIPELINE_TREE)
        )

        with mock.patch(
            COMMONTEMPLATE_TENANT_FILTER,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            response = self.client.post(
                path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                data=json.dumps(
                    {
                        "name": "name",
                        "pipeline_tree": TEST_PIPELINE_TREE,
                        "exclude_task_node_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                        "template_source": "common",
                        "execute_task_nodes_id": ["node8c2af510c04b898e1f9ac8296296"],
                    }
                ),
                content_type="application/json",
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)

            self.assertFalse(data["result"])
            self.assertTrue("message" in data)
            self.assertEqual(data["code"], err_code.UNKNOWN_ERROR.code)

            TaskFlowInstance.objects.create_pipeline_instance.assert_called_once_with(
                template=tmpl,
                execution_project=mock.ANY,
                name="name",
                creator=TEST_USERNAME,
                description="",
                pipeline_tree=TEST_PIPELINE_TREE,
            )

    @mock.patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    @mock.patch(TASKINSTANCE_CREATE_PIPELINE, MagicMock(return_value=TEST_DATA))
    @mock.patch(
        TASKINSTANCE_CREATE,
        MagicMock(return_value=MockTaskFlowInstance(id=TEST_TASKFLOW_ID)),
    )
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_NODE_NAME_HANDLE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock())
    @mock.patch(TASKINSTANCE_CREATE_PIPELINE_INSTANCE, MagicMock(return_value=TEST_DATA))
    def test_create_task__text_value_select_multiple_default_transform(self):
        """文本值下拉框多选默认值未传覆盖参数时，字符串需按逗号拆分并去两端空白转成列表。

        复现：custom_type="text_value_select"、type="1"、default="v1,v2"，不传 constants 覆盖，
        旧逻辑直接保存字符串 "v1,v2"，运行时 process_info_value 会把它当作单个选项，
        导致无法匹配两个独立选项。此处断言创建后的 value 已转换为 ["v1", "v2"]。
        """
        pipeline_tree = {
            **copy.deepcopy(TEST_PIPELINE_TREE),
            "constants": {
                "${key1}": {
                    "source_type": "custom",
                    "index": 0,
                    "is_meta": True,
                    "custom_type": "text_value_select",
                    "value": {
                        "datasource": "0",
                        "items_text": '[{"text": "t1", "value": "v1"}, {"text": "t2", "value": "v2"}]',
                        "type": "1",
                        "default": " v1 , v2 ",
                    },
                }
            },
        }
        pt1 = MockPipelineTemplate(id=1, name="pt1")
        tmpl = MockTaskTemplate(id=1, pipeline_template=pt1, pipeline_tree=copy.deepcopy(pipeline_tree))

        with mock.patch(TASKTEMPLATE_SELECT_RELATE, MagicMock(return_value=MockQuerySet(get_result=tmpl))):
            response = self.client.post(
                path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                data=json.dumps(
                    {
                        "name": "name",
                        "constants": {},
                        "pipeline_tree": pipeline_tree,
                        "flow_type": "common",
                    }
                ),
                content_type="application/json",
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)
            self.assertTrue(data["result"], msg=data)

            called_pipeline_tree = TaskFlowInstance.objects.create_pipeline_instance.call_args[1]["pipeline_tree"]
            self.assertEqual(called_pipeline_tree["constants"]["${key1}"]["value"], ["v1", "v2"])

            TaskFlowInstance.objects.create_pipeline_instance.reset_mock()

    @mock.patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    @mock.patch(TASKINSTANCE_CREATE_PIPELINE, MagicMock(return_value=TEST_DATA))
    @mock.patch(
        TASKINSTANCE_CREATE,
        MagicMock(return_value=MockTaskFlowInstance(id=TEST_TASKFLOW_ID)),
    )
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_NODE_NAME_HANDLE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock())
    @mock.patch(TASKINSTANCE_CREATE_PIPELINE_INSTANCE, MagicMock(return_value=TEST_DATA))
    def test_create_task__text_value_select_single_default_keep_string(self):
        """文本值下拉框单选默认值未传覆盖参数时，应保持原字符串，不做拆分。"""
        pipeline_tree = {
            **copy.deepcopy(TEST_PIPELINE_TREE),
            "constants": {
                "${key1}": {
                    "source_type": "custom",
                    "index": 0,
                    "is_meta": True,
                    "custom_type": "text_value_select",
                    "value": {
                        "datasource": "0",
                        "items_text": '[{"text": "t1", "value": "v1"}, {"text": "t2", "value": "v2"}]',
                        "type": "0",
                        "default": "v1",
                    },
                }
            },
        }
        pt1 = MockPipelineTemplate(id=1, name="pt1")
        tmpl = MockTaskTemplate(id=1, pipeline_template=pt1, pipeline_tree=copy.deepcopy(pipeline_tree))

        with mock.patch(TASKTEMPLATE_SELECT_RELATE, MagicMock(return_value=MockQuerySet(get_result=tmpl))):
            response = self.client.post(
                path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                data=json.dumps(
                    {
                        "name": "name",
                        "constants": {},
                        "pipeline_tree": pipeline_tree,
                        "flow_type": "common",
                    }
                ),
                content_type="application/json",
                HTTP_BK_APP_CODE=TEST_APP_CODE,
                HTTP_BK_USERNAME=TEST_USERNAME,
            )

            data = json.loads(response.content)
            self.assertTrue(data["result"], msg=data)

            called_pipeline_tree = TaskFlowInstance.objects.create_pipeline_instance.call_args[1]["pipeline_tree"]
            self.assertEqual(called_pipeline_tree["constants"]["${key1}"]["value"], "v1")

            TaskFlowInstance.objects.create_pipeline_instance.reset_mock()

    @mock.patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    @mock.patch(TASKINSTANCE_CREATE, MagicMock(return_value=MockTaskFlowInstance(id=TEST_TASKFLOW_ID)))
    @mock.patch(
        "gcloud.taskflow3.models.TaskFlowInstanceManager.create_pipeline_instance",
        MagicMock(return_value=TEST_DATA),
    )
    @mock.patch(TASKINSTANCE_PREVIEW_TREE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_NODE_NAME_HANDLE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock())
    def test_create_task__exclude_nodes_text_value_select_multiple_default_transform(self):
        """exclude_task_nodes 路径：文本值下拉框多选默认值未传覆盖参数时，字符串需按逗号拆分转列表。

        与 create_with_tree 路径（test_create_task__text_value_select_multiple_default_transform）行为一致，
        回归 create_pipeline_instance_exclude_task_nodes 内部的 meta 常量拆分逻辑。
        """
        pt1 = MockPipelineTemplate(id=1, name="pt1")
        tmpl = MockTaskTemplate(
            id=1,
            pipeline_template=pt1,
            pipeline_tree={
                "constants": {
                    "key1": {
                        "is_meta": True,
                        "custom_type": "text_value_select",
                        "value": {
                            "datasource": "0",
                            "items_text": '[{"text": "t1", "value": "v1"}, {"text": "t2", "value": "v2"}]',
                            "type": "1",
                            "default": " v1 , v2 ",
                        },
                    }
                }
            },
        )

        with mock.patch(
            TASKTEMPLATE_SELECT_RELATE,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            with mock.patch.object(
                create_task,
                "resolve_exclude_task_nodes_id",
                MagicMock(return_value=[]),
                create=True,
            ):
                response = self.client.post(
                    path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                    data=json.dumps(
                        {
                            "name": "name",
                            "constants": {},
                            "exclude_task_nodes_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                            "flow_type": "common",
                        }
                    ),
                    content_type="application/json",
                    HTTP_BK_APP_CODE=TEST_APP_CODE,
                    HTTP_BK_USERNAME=TEST_USERNAME,
                )

                data = json.loads(response.content)
                self.assertTrue(data["result"], msg=data)

                called_pipeline_tree = TaskFlowInstanceManager.create_pipeline_instance.call_args[1]["pipeline_tree"]
                self.assertEqual(called_pipeline_tree["constants"]["key1"]["value"], ["v1", "v2"])

    @mock.patch(
        PROJECT_GET,
        MagicMock(
            return_value=MockProject(
                project_id=TEST_PROJECT_ID,
                name=TEST_PROJECT_NAME,
                bk_biz_id=TEST_BIZ_CC_ID,
                from_cmdb=True,
            )
        ),
    )
    @mock.patch(TASKINSTANCE_CREATE, MagicMock(return_value=MockTaskFlowInstance(id=TEST_TASKFLOW_ID)))
    @mock.patch(
        "gcloud.taskflow3.models.TaskFlowInstanceManager.create_pipeline_instance",
        MagicMock(return_value=TEST_DATA),
    )
    @mock.patch(TASKINSTANCE_PREVIEW_TREE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_JSON_SCHEMA_VALIDATE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_NODE_NAME_HANDLE, MagicMock())
    @mock.patch(APIGW_CREATE_TASK_VALIDATE_WEB_PIPELINE_TREE, MagicMock())
    def test_create_task__exclude_nodes_text_value_select_single_default_keep_string(self):
        """exclude_task_nodes 路径：文本值下拉框单选默认值未传覆盖参数时，应保持原字符串不做拆分。"""
        pt1 = MockPipelineTemplate(id=1, name="pt1")
        tmpl = MockTaskTemplate(
            id=1,
            pipeline_template=pt1,
            pipeline_tree={
                "constants": {
                    "key1": {
                        "is_meta": True,
                        "custom_type": "text_value_select",
                        "value": {
                            "datasource": "0",
                            "items_text": '[{"text": "t1", "value": "v1"}, {"text": "t2", "value": "v2"}]',
                            "type": "0",
                            "default": "v1",
                        },
                    }
                }
            },
        )

        with mock.patch(
            TASKTEMPLATE_SELECT_RELATE,
            MagicMock(return_value=MockQuerySet(get_result=tmpl)),
        ):
            with mock.patch.object(
                create_task,
                "resolve_exclude_task_nodes_id",
                MagicMock(return_value=[]),
                create=True,
            ):
                response = self.client.post(
                    path=self.url().format(template_id=TEST_TEMPLATE_ID, project_id=TEST_PROJECT_ID),
                    data=json.dumps(
                        {
                            "name": "name",
                            "constants": {},
                            "exclude_task_nodes_id": ["ne584c1e69f53d109f0d99eacc3bd670"],
                            "flow_type": "common",
                        }
                    ),
                    content_type="application/json",
                    HTTP_BK_APP_CODE=TEST_APP_CODE,
                    HTTP_BK_USERNAME=TEST_USERNAME,
                )

                data = json.loads(response.content)
                self.assertTrue(data["result"], msg=data)

                called_pipeline_tree = TaskFlowInstanceManager.create_pipeline_instance.call_args[1]["pipeline_tree"]
                self.assertEqual(called_pipeline_tree["constants"]["key1"]["value"], "v1")
