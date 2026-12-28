from django.core.exceptions import ImproperlyConfigured


def resolve_iam_identity(version, app_code, app_secret, environ):
    """Keep an existing V3 system and its caller independent of the platform application."""
    if version != "v3":
        return app_code, app_code, app_secret

    system_id = environ.get("BKAPP_BK_IAM_SYSTEM_ID", app_code)
    code = environ.get("BKAPP_SOPS_IAM_APP_CODE")
    secret = environ.get("BKAPP_SOPS_IAM_APP_SECRET_KEY")
    if code is None and secret is None:
        return system_id, app_code, app_secret
    if not (code and code.strip() and secret and secret.strip()):
        raise ImproperlyConfigured("Set BKAPP_SOPS_IAM_APP_CODE and BKAPP_SOPS_IAM_APP_SECRET_KEY together")
    return system_id, code, secret
