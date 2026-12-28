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

import os

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

import env


class Command(BaseCommand):
    def handle(self, *args, **kwargs):
        if not env.IS_PAAS_V3:
            print("[bk-sops]current version is not open v3,skip sync_saas_apigw")
            return

        # 同步 stage 配置不会限制版本发布范围，空的发布环境列表会触发全环境发布。
        stage = getattr(settings, "BK_APIGW_STAGE_NAME", None)
        expected_stage = {"dev": "dev", "stag": "stage", "prod": "prod"}.get(settings.ENVIRONMENT)
        if not expected_stage or stage != expected_stage:
            raise CommandError(f"请检查 {settings.ENVIRONMENT} 环境的 BK_APIGW_STAGE_NAME 配置，已停止同步网关")

        definition_file_path = os.path.join(__file__.rsplit("/", 1)[0], "data/api-definition.yml")
        resources_file_path = os.path.join(__file__.rsplit("/", 1)[0], "data/api-resources.yml")

        print("[bk-sops]call sync_apigw_config with definition: %s" % definition_file_path)
        call_command("sync_apigw_config", file=definition_file_path)

        print("[bk-sops]call sync_apigw_stage with definition: %s" % definition_file_path)
        call_command("sync_apigw_stage", file=definition_file_path)

        print("[bk-sops]call sync_apigw_resources with resources: %s" % resources_file_path)
        try:
            call_command("sync_apigw_resources", file=resources_file_path)
        except (Exception, SystemExit) as error:
            # apigw-manager converts HTTP failures to SystemExit(1).
            if not isinstance(error, SystemExit) or error.code not in (None, 0):
                self.stderr.write(
                    "[bk-sops]网关资源同步失败，后续文档同步和版本发布未执行。"
                    "若上方错误是日志接口资源名称重复，请核对目标网关是否保留旧路径，"
                    "并按 docs/zh_hans/deploy/apigw_log_resource_migration.md 原地迁移后重试。"
                )
            raise

        print("[bk-sops]call sync_resource_docs_by_archive with definition: %s" % definition_file_path)
        call_command("sync_resource_docs_by_archive", file=definition_file_path)

        print(f"[bk-sops]call create_version_and_release_apigw with stage: {stage}, file: {definition_file_path}")
        call_command("create_version_and_release_apigw", "--generate-sdks", file=definition_file_path, stage=[stage])

        print("[bk-sops] call grant_apigw_permissions with definition: %s" % definition_file_path)
        call_command("grant_apigw_permissions", file=definition_file_path)

        if settings.SYNC_APIGW_MCP_SERVERS:
            print("[bk-sops]call sync_apigw_stage_mcp_servers with definition: %s" % definition_file_path)
            call_command("sync_apigw_stage_mcp_servers", file=definition_file_path)
        else:
            print("[bk-sops]skip MCP server sync by configuration")

        print("[bk-sops]call fetch_apigw_public_key")
        call_command("fetch_apigw_public_key")
