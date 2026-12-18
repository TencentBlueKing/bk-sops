from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("bksops_iam_migrations", "0019_sync_bk_sops_iam_v4_role_metadata")]
    operations = [
        migrations.CreateModel(
            name="PendingCreatorGrant",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("tenant_id", models.CharField(max_length=64)),
                ("resource_type", models.CharField(max_length=32)),
                ("resource_id", models.BigIntegerField()),
                ("creator", models.CharField(max_length=255)),
                ("project_id", models.BigIntegerField(null=True)),
            ],
            options={"unique_together": {("tenant_id", "resource_type", "resource_id")}},
        )
    ]
