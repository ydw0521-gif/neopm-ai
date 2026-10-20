from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('ai', '0008_knowledge_retrieval_settings')]

    operations = [
        migrations.AddField(model_name='knowledgebase', name='chunking_config', field=models.JSONField(default=dict)),
        migrations.AddField(model_name='knowledgeversion', name='chunking_config', field=models.JSONField(default=dict)),
        migrations.AddField(model_name='knowledgeversion', name='chunking_fingerprint',
                            field=models.CharField(blank=True, default='', max_length=64)),
        migrations.RemoveConstraint(model_name='knowledgeversion', name='ai_kv_document_digest'),
        migrations.AddConstraint(model_name='knowledgeversion', constraint=models.UniqueConstraint(
            fields=('document', 'digest', 'chunking_fingerprint'), name='ai_kv_document_digest')),
    ]
