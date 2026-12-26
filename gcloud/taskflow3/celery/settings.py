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

from celery.signals import worker_init
from kombu import Exchange, Queue

CHILD_EVENT_QUEUE = "task_callback_v2"
VERSIONED_RETRY_QUEUE = "node_auto_retry_v2"
EVENT_QUEUES = {"task_callback": CHILD_EVENT_QUEUE, "node_auto_retry": VERSIONED_RETRY_QUEUE}

CELERY_QUEUES = [
    Queue(
        "node_auto_retry",
        Exchange("default", type="direct"),
        routing_key="node_auto_retry",
        queue_arguments={"x-max-priority": 255},
    ),
    Queue(
        "timeout_node_execute",
        Exchange("default", type="direct"),
        routing_key="timeout_node_execute",
        queue_arguments={"x-max-priority": 255},
    ),
    Queue(
        "timeout_nodes_record",
        Exchange("default", type="direct"),
        routing_key="timeout_nodes_record",
        queue_arguments={"x-max-priority": 255},
    ),
    Queue(
        "task_callback",
        Exchange("default", type="direct"),
        routing_key="task_callback",
        queue_arguments={"x-max-priority": 255},
    ),
    Queue(
        "ai_notify",
        Exchange("default", type="direct"),
        routing_key="ai_notify",
        queue_arguments={"x-max-priority": 255},
    ),
]

# 旧 worker 会覆盖整列回调记录、忽略自动重试版本。新消息只交给理解事件协议的 worker。
for name in EVENT_QUEUES.values():
    CELERY_QUEUES.append(
        Queue(name, Exchange("default", type="direct"), routing_key=name, queue_arguments={"x-max-priority": 255})
    )


@worker_init.connect
def subscribe_event_queues(sender, **kwargs):
    """沿用已有 -Q 分工，让升级后的 worker 同时排空旧队列并处理新事件。"""
    queues = sender.app.amqp.queues
    for legacy, current in EVENT_QUEUES.items():
        if legacy in queues.consume_from and current not in queues.consume_from and current in queues:
            queues.select_add(queues[current])
