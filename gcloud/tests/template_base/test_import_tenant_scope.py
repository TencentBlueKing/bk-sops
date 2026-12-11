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

from django.test import TestCase

from gcloud.common_template.models import CommonTemplate
from gcloud.tasktmpl3.models import TaskTemplate
from gcloud.template_base.domains.importer import TemplateImporter


class TemplateImporterTenantScopeTestCase(TestCase):
    """SOPS-01：导入时覆盖已存在流程必须校验归属，不能靠构造模板 ID 跨租户改写。"""

    CROSS_TENANT_TEMPLATE_ID = 999999

    def _import_data(self, override_template_id):
        return [
            {
                "override_template_id": override_template_id,
                "refer_template_config": None,
                "name": "cross-tenant-flow",
                "pipeline_tree": {"activities": {}},
                "description": "",
                "template_kwargs": {},
                "id": "tmp-template-id",
            }
        ]

    def test_override_cross_tenant_template_is_rejected(self):
        importer = TemplateImporter(TaskTemplate)

        result = importer.import_template(
            operator="tester",
            template_data=self._import_data(self.CROSS_TENANT_TEMPLATE_ID),
            project_id=1,
            tenant_id="tenant-a",
        )

        self.assertTrue(result["result"])
        self.assertEqual(len(result["data"]), 1)
        self.assertFalse(result["data"][0]["result"])
        self.assertIn("流程不存在", str(result["data"][0]["message"]))

    def test_override_missing_common_template_is_rejected(self):
        """公共流程的租户字段在模板自身，覆盖查询必须按 tenant_id 过滤且不能报错。"""
        importer = TemplateImporter(CommonTemplate)

        result = importer.import_template(
            operator="tester",
            template_data=self._import_data(self.CROSS_TENANT_TEMPLATE_ID),
            project_id=None,
            tenant_id="tenant-a",
        )

        self.assertTrue(result["result"])
        self.assertEqual(len(result["data"]), 1)
        self.assertFalse(result["data"][0]["result"])
        self.assertIn("流程不存在", str(result["data"][0]["message"]))
