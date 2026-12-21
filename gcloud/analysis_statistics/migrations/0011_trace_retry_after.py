from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("analysis_statistics", "0010_trace_delivery"),
    ]

    operations = [
        migrations.AddField(
            model_name="taskexecutiontrace",
            name="retry_after",
            field=models.DateTimeField(null=True),
        ),
    ]
