from django.conf import settings

from gcloud.iam_auth.domains import IAM_V4_CALLBACK_PATH


class CallbackUnauthorized(Exception):
    pass


class CallbackTenantMissing(Exception):
    pass


def is_v4_callback_request(request):
    return (
        settings.IAM_VERSION == "v4"
        and getattr(request, "path_info", None) == IAM_V4_CALLBACK_PATH
        and request.method == "POST"
    )


def is_gateway_callback(request):
    # 只信任 APIGW 中间件验签后写入的身份，不能使用调用方自行传入的应用编码。
    jwt = getattr(request, "jwt", None)
    app = getattr(request, "app", None)
    return (
        is_v4_callback_request(request)
        and jwt is not None
        and jwt.gateway_name == settings.BK_APIGW_NAME
        and app is not None
        and app.verified is True
        and app.bk_app_code in ("bk_iam_v4", "bk_audit")
    )


def authenticate_callback(request):
    if not is_gateway_callback(request):
        raise CallbackUnauthorized("gateway authentication failed")

    tenant_id = request.headers.get(settings.IAM_V4_TENANT_HEADER, "").strip()
    if not tenant_id:
        raise CallbackTenantMissing("tenant header is required")

    # 已登录的请求可能跳过网关用户中间件，不能依赖会话用户推断回调租户。
    user_tenant = (request.jwt.payload.get("user") or {}).get("tenant_id")
    app = request.app
    if user_tenant and user_tenant != tenant_id:
        raise CallbackUnauthorized("user tenant mismatch")
    if app.tenant_mode != "global":
        if app.tenant_id and app.tenant_id != tenant_id:
            raise CallbackUnauthorized("app tenant mismatch")
        if not app.tenant_id and (app.tenant_mode == "single" or settings.ENABLE_MULTI_TENANT_MODE):
            raise CallbackUnauthorized("missing app tenant")
    return tenant_id
