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

from gcloud.constants import COMMON, NON_COMMON_TEMPLATE_TYPES, PROJECT
from gcloud.utils.validate import ObjectJsonBodyValidator


def periodic_template_source(params):
    """鉴权和落库共用同一来源，兼容旧版 business 别名。"""
    source = params.get("template_source", PROJECT)
    if isinstance(source, str):
        source = source.strip()
        if source in NON_COMMON_TEMPLATE_TYPES:
            return PROJECT
        if source == COMMON:
            return COMMON
    raise ValueError("template_source must be project, business or common")


class CreatePriodicTaskValidator(ObjectJsonBodyValidator):
    def validate(self, request, *args, **kwargs):

        valid, err = super().validate(request, *args, **kwargs)

        if not valid:
            return valid, err

        try:
            periodic_template_source(self.data)
        except ValueError as exc:
            return False, str(exc)
        return True, ""
