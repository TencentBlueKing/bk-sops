from django.conf import settings


def resolve_task_tenant(tenant_id):
    """7.2 的在途消息和已保存的执行上下文没有租户，只在单租户下采用历史数据所属的 default。"""
    if tenant_id is None and not settings.ENABLE_MULTI_TENANT_MODE:
        return "default"
    if not tenant_id:
        raise ValueError("Task execution requires a tenant")
    return tenant_id
