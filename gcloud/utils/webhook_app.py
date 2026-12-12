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

import logging

from webhook.apps import WebhookConfig
from webhook.requester import Requester
from webhook.requester.base import RequestResult

from gcloud.utils.validate import OutboundCallbackValidator, OutboundRequestValidationError, safe_outbound_request

logger = logging.getLogger("root")


class SopsWebhookRequester(Requester):
    def __init__(self, config):
        super().__init__({**config, "allow_redirects": False})

    def request(self, *args, **kwargs):
        request_config = dict(self.request_config)
        method = request_config.pop("method", "GET")
        url = request_config.pop("url", "")
        request_config.pop("allow_redirects", None)
        try:
            response = safe_outbound_request(
                method=method,
                url=url,
                validator=OutboundCallbackValidator.validate,
                max_redirects=0,
                **request_config,
            )
        except OutboundRequestValidationError:
            return RequestResult(result=False, exe_data="webhook host is not allowed")
        except Exception as e:
            logger.exception("[SopsWebhookRequester.request error] %s", e)
            return RequestResult(result=False, exe_data=str(e))

        if response is not None and 300 <= response.status_code < 400:
            return RequestResult(result=False, response=response, exe_data="webhook redirects are not allowed")
        return RequestResult(result=True, response=response)


class SopsWebhookConfig(WebhookConfig):
    def ready(self):
        super().ready()

        from webhook import api, handlers

        # The pinned library has no requester setting. These aliases are used by
        # endpoint verification and the existing Celery delivery task respectively.
        api.Requester = handlers.Requester = SopsWebhookRequester
