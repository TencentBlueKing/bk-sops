from threading import local

from django.conf import settings

# 创建线程局部存储对象
_thread_locals = local()


def get_current_tenant_id():
    """获取当前线程的租户ID"""
    return getattr(_thread_locals, "tenant_id", "default")


def set_current_tenant_id(tenant_id):
    """设置当前线程的租户ID"""
    _thread_locals.tenant_id = tenant_id


def set_session_tenant(user):
    """首次登录和会话复用使用同一租户规则。仅调整当前请求，不覆盖登录平台保存的租户。"""
    tenant_id = getattr(user, "tenant_id", "") or ""
    if not settings.ENABLE_MULTI_TENANT_MODE:
        if settings.IAM_VERSION == "v3" and tenant_id not in ("", "default"):
            # V3 单租户的业务数据在 default，查询登录平台用户信息仍需原租户。
            user.login_tenant_id = tenant_id
            tenant_id = "default"
        tenant_id = tenant_id or "default"
        user.tenant_id = tenant_id
    set_current_tenant_id(tenant_id)
