from django.db import migrations


class Migration(migrations.Migration):
    # 保留历史迁移节点。IAM 模型由发布命令 ensure_iam_v4_model 统一检查和补齐。
    dependencies = [("bksops_iam_migrations", "0015_bk_sops_202212122120")]
    operations = [migrations.RunPython(migrations.RunPython.noop)]
