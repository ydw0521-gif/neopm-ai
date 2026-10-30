from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('ops', '0004_dockerlogsource')]

    operations = [
        # 移除运行时模型状态，保留历史表和已有配置，避免清理代码时删除数据。
        migrations.SeparateDatabaseAndState(
            database_operations=[],
            state_operations=[migrations.DeleteModel(name='FileLogSource')],
        ),
    ]
