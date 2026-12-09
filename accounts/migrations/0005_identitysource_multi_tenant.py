from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('accounts', '0004_identity_source_lifecycle')]
    operations = [
        migrations.AddField(model_name='identitysource', name='multi_tenant', field=models.BooleanField(default=False)),
        migrations.AddConstraint(model_name='identitysource', constraint=models.UniqueConstraint(
            fields=['multi_tenant'], condition=models.Q(multi_tenant=True, is_deleted=False), name='accounts_one_multi_directory')),
    ]
