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

from unittest import mock

from django.test import TestCase

from gcloud.taskflow3.celery.tasks import TASK_FINISHED, ai_wechat_group_notify_request

TASKS_MODULE = "gcloud.taskflow3.celery.tasks"


def _notify(url):
    ai_wechat_group_notify_request(
        url=url,
        chat_id="chat-id",
        content="content",
        sent_wehchat_msg_type="markdown",
        msg_type=TASK_FINISHED,
        task_id="1",
    )


class AiNotifyWebhookSsrfTestCase(TestCase):
    """SOPS-15：AI 分析群通知的 web_hook 来自模板配置，发起请求前必须做地址校验。"""

    @mock.patch(f"{TASKS_MODULE}.requests.post")
    def test_rejects_internal_webhook_url(self, mocked_post):
        _notify("http://127.0.0.1:8080/hook")

        mocked_post.assert_not_called()

    @mock.patch(f"{TASKS_MODULE}.requests.post")
    def test_rejects_metadata_webhook_url(self, mocked_post):
        _notify("http://169.254.169.254/latest/meta-data")

        mocked_post.assert_not_called()

    @mock.patch(f"{TASKS_MODULE}.requests.post")
    def test_posts_to_public_webhook_without_following_redirects(self, mocked_post):
        mocked_post.return_value.ok = True

        _notify("https://8.8.8.8/hook")

        mocked_post.assert_called_once()
        self.assertFalse(mocked_post.call_args.kwargs["allow_redirects"])
