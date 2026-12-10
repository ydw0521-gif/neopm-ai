from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('ai', '0003_knowledge_organization_policy')]
    operations = [migrations.AddField(model_name='knowledgebase', name='is_shared', field=models.BooleanField(default=False))]
