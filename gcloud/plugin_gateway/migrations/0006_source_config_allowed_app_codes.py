from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("plugin_gateway", "0005_drop_stale_sweep_periodic_task"),
    ]

    operations = [
        migrations.AddField(
            model_name="plugingatewaysourceconfig",
            name="allowed_app_codes",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
