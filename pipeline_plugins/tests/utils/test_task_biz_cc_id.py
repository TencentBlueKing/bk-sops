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

from types import SimpleNamespace
from unittest import TestCase

from pipeline_plugins.base.utils import get_task_biz_cc_id


def _data(biz_cc_id=None):
    inputs = {} if biz_cc_id is None else {"biz_cc_id": biz_cc_id}
    return SimpleNamespace(get_one_of_inputs=lambda key, default=None: inputs.get(key, default))


def _parent_data(biz_cc_id):
    return SimpleNamespace(inputs=SimpleNamespace(biz_cc_id=biz_cc_id))


class GetTaskBizCcIdTestCase(TestCase):
    """SOPS-17：节点级 biz_cc_id 不允许偏离任务所属业务，避免跨业务混淆代理人。"""

    def test_uses_task_business_when_node_has_no_override(self):
        biz_cc_id, error = get_task_biz_cc_id(_data(), _parent_data(2))

        self.assertEqual(biz_cc_id, 2)
        self.assertIsNone(error)

    def test_accepts_same_business_with_string_override(self):
        biz_cc_id, error = get_task_biz_cc_id(_data("2"), _parent_data(2))

        self.assertEqual(biz_cc_id, 2)
        self.assertIsNone(error)

    def test_rejects_other_business_override(self):
        biz_cc_id, error = get_task_biz_cc_id(_data(3), _parent_data(2))

        self.assertIsNone(biz_cc_id)
        self.assertIn("不一致", str(error))
