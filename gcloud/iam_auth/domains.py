from django.conf import settings

IAM_V4_CALLBACK_PATH = "/iam/resource/api/v4/"


def _gateway_url(name):
    template = getattr(settings, "BK_API_URL_TMPL", "")
    if not template:
        return ""
    endpoint = template.format(api_name=name, gateway_name=name).rstrip("/")
    stage_name = getattr(settings, "BK_APIGW_STAGE_NAME", "stage")
    return "{}/{}".format(endpoint, stage_name.strip("/"))


def build_iam_v4_callback_url():
    gateway = _gateway_url(settings.BK_APIGW_NAME)
    return gateway + IAM_V4_CALLBACK_PATH if gateway else ""


def build_iam_v4_api_url():
    override = getattr(settings, "BK_IAM_V4_API_URL", "")
    if override:
        return override.rstrip("/")
    return _gateway_url(settings.BKIAM_APIGW_NAME)
