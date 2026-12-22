from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from gcloud.iam_auth.exceptions import IAMV4Error
from gcloud.iam_auth.model_registration import ensure_switch_model


class Command(BaseCommand):
    help = "Validate the V4 model and create only missing systems, resources, actions and roles"

    def handle(self, *args, **options):
        if not settings.IAM_VERSION_EXPLICIT or settings.IAM_VERSION != "v4" or settings.BK_IAM_SKIP:
            return
        try:
            ensure_switch_model(settings.IAM_V4_MODEL_REGISTRATION_TENANT_ID)
        except IAMV4Error as error:
            raise CommandError(str(error)) from error
