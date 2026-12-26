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
from abc import ABCMeta, abstractmethod
from contextvars import ContextVar

from pipeline.eri.models import State

# forced_fail 同步触发失败信号。仅暂存本次组合操作对应的失败，跳过后再裁决。
timeout_skip = ContextVar("timeout_skip", default=None)


class NodeTimeoutStrategy(metaclass=ABCMeta):
    TIMEOUT_NODE_OPERATOR = "sops_system"
    ex_data_hint = "The node has been terminated by the system due to exceeding the 'Timeout Setting'."

    @abstractmethod
    def deal_with_timeout_node(self, task, node_id):
        pass


class ForcedFailStrategy(NodeTimeoutStrategy):
    def deal_with_timeout_node(self, task, node_id):
        return task.nodes_action("forced_fail", node_id, self.TIMEOUT_NODE_OPERATOR, full_ex_data=self.ex_data_hint)


class ForcedFailAndSkipStrategy(NodeTimeoutStrategy):
    def deal_with_timeout_node(self, task, node_id):
        pending = {"node_id": node_id}
        token = timeout_skip.set(pending)
        skipped = False
        try:
            fail_result = task.nodes_action(
                "forced_fail", node_id, self.TIMEOUT_NODE_OPERATOR, full_ex_data=self.ex_data_hint
            )
            if not fail_result["result"]:
                return fail_result
            if "version" in pending and not State.objects.filter(**pending, name="FAILED").exists():
                return {"result": False, "message": "节点状态已经变化"}
            result = task.nodes_action("skip", node_id, self.TIMEOUT_NODE_OPERATOR)
            skipped = result["result"]
            return result
        finally:
            timeout_skip.reset(token)
            if not skipped and "version" in pending and State.objects.filter(**pending, name="FAILED").exists():
                from gcloud.taskflow3.signals.handlers import handle_failed_node

                handle_failed_node(**pending)


node_timeout_handler = {
    "forced_fail": ForcedFailStrategy(),
    "forced_fail_and_skip": ForcedFailAndSkipStrategy(),
}
