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
from rest_framework import serializers

from gcloud.apigw.serializers import WebhookSerializer
from gcloud.core.apis.drf.serilaziers.task_template import WebhookConfigQuerySerializer


class WebhookEndpointValidationTestCase(TestCase):
    """SOPS-15：webhook 由服务端发起请求，保存/验证配置时必须排除内网地址。"""

    def test_apply_webhook_serializer_rejects_private_endpoint(self):
        with self.assertRaises(serializers.ValidationError):
            WebhookSerializer().validate_endpoint("http://127.0.0.1/hook")

    def test_apply_webhook_serializer_allows_blank_endpoint(self):
        # 关闭 webhook 时 endpoint 允许为空
        self.assertEqual(WebhookSerializer().validate_endpoint(""), "")

    def test_apply_webhook_serializer_allows_public_endpoint(self):
        endpoint = "https://8.8.8.8/hook"

        self.assertEqual(WebhookSerializer().validate_endpoint(endpoint), endpoint)

    def test_verify_webhook_serializer_rejects_private_endpoint(self):
        with self.assertRaises(serializers.ValidationError):
            WebhookConfigQuerySerializer().validate_endpoint("http://10.0.0.8/hook")

    def test_verify_webhook_serializer_allows_public_endpoint(self):
        endpoint = "https://8.8.8.8/hook"

        self.assertEqual(WebhookConfigQuerySerializer().validate_endpoint(endpoint), endpoint)
