from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('accounts', '0003_identitysource_identitytenantbinding_localrole_and_more')]
    operations = [
        migrations.AddField(model_name='identitysource', name='is_deleted', field=models.BooleanField(default=False)),
        migrations.AddField(model_name='identitysource', name='data_source_id', field=models.PositiveBigIntegerField(blank=True, null=True)),
    ]
