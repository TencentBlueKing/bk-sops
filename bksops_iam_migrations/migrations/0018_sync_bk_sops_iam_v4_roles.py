from django.db import migrations


class Migration(migrations.Migration):
    # 保留历史迁移节点。IAM 模型由发布命令 ensure_iam_v4_model 统一检查和补齐。
    dependencies = [("bksops_iam_migrations", "0017_retry_bk_sops_iam_v4_model")]
    operations = [migrations.RunPython(migrations.RunPython.noop)]
