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
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from gcloud.plugin_gateway.models import PluginGatewaySourceConfig


class Command(BaseCommand):
    help = "预览或初始化插件网关来源的调用方白名单。只补空名单，不修改已有授权。"

    def add_arguments(self, parser):
        parser.add_argument("--source", help="来源 source_key。不指定时列出待绑定的启用来源")
        parser.add_argument("--app-code", action="append", dest="app_codes", help="允许调用的应用编码，可重复指定")
        parser.add_argument("--apply", action="store_true", help="写入指定来源，默认仅预览")

    def handle(self, *args, **options):
        source = options["source"]
        codes = sorted(set(options["app_codes"] or []))
        apply = options["apply"]
        sources = PluginGatewaySourceConfig.objects.filter(is_enabled=True)
        if not source and not codes and not apply:
            for key in sources.filter(allowed_app_codes=[]).values_list("source_key", flat=True):
                self.stdout.write(f"待绑定来源 {key}")
            return
        if not source or not codes or any(not code or code.strip() != code or len(code) > 64 for code in codes):
            raise CommandError("请同时指定 --source 和有效的 --app-code")

        with transaction.atomic():
            config = sources.select_for_update().filter(source_key=source).first()
            if config is None:
                raise CommandError("来源不存在或已停用")
            if config.allowed_app_codes:
                if sorted(config.allowed_app_codes) != codes:
                    raise CommandError("来源已有其他授权，拒绝覆盖")
                self.stdout.write(f"{source} 已绑定，跳过")
                return
            if apply:
                config.allowed_app_codes = codes
                config.save(update_fields=["allowed_app_codes", "update_time"])
            self.stdout.write(f"{'已绑定' if apply else '预览'} {source} -> {', '.join(codes)}")
