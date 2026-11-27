from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('ai', '0017_datadashboard_datadashboardcard_and_more')]
    operations = [
        migrations.AddField(model_name='datadashboard', name='tabs', field=models.JSONField(default=list, blank=True)),
        migrations.AddField(model_name='datadashboardcard', name='tab_id', field=models.CharField(max_length=36, blank=True, default='')),
    ]
