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

from __future__ import absolute_import

import os

from blueapps.contrib.encrypt import decrypt_encrypted_environment

# 在导入 Celery 和读取应用身份之前还原旧版敏感变量或 KMS 信封。
decrypt_encrypted_environment()

__all__ = ["celery_app", "RUN_VER", "APP_CODE", "SECRET_KEY", "BASE_DIR"]

# This will make sure the app is always imported when
# Django starts so that shared_task will use this app.
from blueapps.core.celery import celery_app  # noqa: E402
from celery.signals import worker_init  # noqa: E402
from kombu.pidbox import Node  # noqa: E402


class _JsonControlReplyNode(Node):
    def reply(self, data, exchange, routing_key, ticket, **kwargs):
        # 独立 Exporter 只接收 JSON。仅修改控制回包，保持任务和控制请求原有的序列化方式。
        self.mailbox._publish_reply(data, exchange, routing_key, ticket, channel=self.channel, serializer="json")


@worker_init.connect
def _configure_worker_control_replies(sender, **kwargs):
    if sender.app is celery_app:
        sender.app.control.mailbox.node_cls = _JsonControlReplyNode


def get_env_or_raise(key):
    """Get an environment variable, if it does not exist, raise an exception"""
    value = os.environ.get(key)
    if not value:
        raise RuntimeError(
            ('Environment variable "{}" not found, you must set this variable to run this application.').format(key)
        )
    return value


# app 基本信息默认设置，本地开发可以修改这里，预发布环境和正式环境会从环境变量自动获取
RUN_VER = "open"
APP_ID = ""
APP_TOKEN = ""
BK_PAAS_HOST = ""
BK_URL = BK_PAAS_HOST

APP_CODE = APP_ID = os.environ.get("APP_ID", APP_ID) or os.getenv("BKPAAS_APP_ID")
SECRET_KEY = APP_TOKEN = os.environ.get("APP_TOKEN", APP_TOKEN) or os.getenv("BKPAAS_APP_SECRET")
RUN_VER = os.environ.get("RUN_VER", RUN_VER)

# Build paths inside the project like this: os.path.join(BASE_DIR, ...)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
