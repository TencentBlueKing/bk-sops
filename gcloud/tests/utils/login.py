from unittest.mock import patch


def mock_session_tenant(test_case, user, tenant_id="default"):
    """为 force_login 会话提供与用户匹配的登录平台租户信息。"""
    test_case.client.cookies["bk_token"] = "test-token"
    test_case.enterContext(
        patch(
            "gcloud.core.middlewares.get_bk_token_userinfo",
            return_value={"bk_username": user.username, "tenant_id": tenant_id},
        )
    )
