"""为兼容服务显式配置思考模式与 JSON 输出，不影响既有配置默认行为。"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('ai', '0001_initial')]
    operations = [
        migrations.AddField(model_name='modelconfiguration', name='thinking_mode',
            field=models.CharField(choices=[('default', '服务默认'), ('disabled', '关闭'), ('enabled', '开启')], default='default', max_length=12)),
        migrations.AddField(model_name='modelconfiguration', name='json_mode', field=models.BooleanField(default=False)),
    ]
