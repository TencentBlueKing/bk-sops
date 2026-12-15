import logging
import os
import sys

from bkai_init import BkaiInit
from django.conf import settings
from django.core.management.base import BaseCommand

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "校验并同步 AIDEV 智能体初始化包（bkai.yaml）到线上空间"

    def handle(self, *args, **options):
        logging.basicConfig(level=logging.INFO, stream=sys.stdout)

        # 仅显式真值开启同步，避免字符串 "0" / "false" 被当成开启。
        sync_switch = os.environ.get("BKAI_SYNC_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}
        if not sync_switch:
            self.stdout.write(self.style.WARNING("已跳过 AIDEV 智能体同步：如需执行请配置环境变量 BKAI_SYNC_ENABLED"))
            return

        multi_tenant_mode = settings.ENABLE_MULTI_TENANT_MODE

        # 由 SDK 使用部署环境中的 BKPAAS_ADMIN_USERNAME 向 BK User 解析执行身份。
        initializer = BkaiInit(
            base_url=f"{settings.BK_API_URL_TMPL.format(api_name='bk-aidev')}/{settings.BK_APIGW_STAGE_NAME}",
            app_code=settings.APP_CODE,
            app_secret=settings.SECRET_KEY,
            access_token=os.environ.get("BKAI_ACCESS_TOKEN") or os.environ.get("ACCESS_TOKEN"),
            bk_user_base_url=f"{settings.BK_API_URL_TMPL.format(api_name='bk-user')}/{settings.BK_APIGW_STAGE_NAME}",
            tenant_id=os.environ.get("BKAI_TENANT_ID") or "system",
            multi_tenant_mode=multi_tenant_mode,
            space=os.environ.get("BKAI_SPACE_ID", "system-bkaidev"),
            variables={
                "SKILL_BASE_IMAGE": "registry.example.com/team/skill:1.0",
                "GENERATE_TYPE": "global" if multi_tenant_mode else "space",
            },
        )

        package = os.environ.get("BKAI_PACKAGE") or os.path.join(settings.BASE_DIR, "ai-agent", "bkai.yaml")

        # 1. 本地协议校验
        initializer.validate(package)

        # 2. 查看线上当前配置
        initializer.show(package, resources={"agent/ai-sops"})

        # 3. 预览同步和发布计划
        initializer.plan(package, publish=True, publish_config_only=False)

        # 4. 执行同步和发布
        initializer.sync(package, publish=True, publish_config_only=False)

        self.stdout.write(self.style.SUCCESS("智能体初始化包同步完成"))
