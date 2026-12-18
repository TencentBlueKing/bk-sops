from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from bksops_iam_migrations.models import PendingCreatorGrant
from gcloud.iam_auth.resource_creator_action.utils import deliver


class Command(BaseCommand):
    help = "Preview or retry outstanding V3 creator grants after switching IAM versions"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        if not settings.IAM_SWITCH_ENABLED:
            return
        if settings.IAM_VERSION == "v4":
            if options["apply"] and not settings.BK_IAM_SKIP:
                from gcloud.iam_auth.model_registration import ensure_switch_model

                ensure_switch_model(settings.IAM_V4_MODEL_REGISTRATION_TENANT_ID)
            return
        pending = PendingCreatorGrant.objects.order_by("id")
        self.stdout.write(f"Pending IAM V3 creator grants: {pending.count()}")
        if not options["apply"]:
            return
        for grant in pending.iterator(chunk_size=200):
            try:
                deliver(grant)
            except Exception as error:
                raise CommandError(f"IAM V3 grant {grant.pk} failed, retry after recovery") from error
