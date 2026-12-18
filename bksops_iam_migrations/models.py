from django.db import models


class PendingCreatorGrant(models.Model):
    """Only resource creations in the explicit rollback window are journalled."""

    id = models.BigAutoField(primary_key=True)
    tenant_id = models.CharField(max_length=64)
    resource_type = models.CharField(max_length=32)
    resource_id = models.BigIntegerField()
    creator = models.CharField(max_length=255)
    project_id = models.BigIntegerField(null=True)

    class Meta:
        unique_together = ("tenant_id", "resource_type", "resource_id")
