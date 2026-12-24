from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("data_migrate", "0001_initial")]

    operations = [
        migrations.AlterField(
            model_name="migratelog",
            name="migrate_switch",
            field=models.BooleanField(default=False, verbose_name="迁移任务开关,默认为关闭状态"),
        ),
    ]
