import uuid
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('ai', '0003_contractdraft')]
    operations = [migrations.CreateModel(
        name='AgentConversation',
        fields=[
            ('tenant_id', models.PositiveBigIntegerField(db_index=True)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('updated_at', models.DateTimeField(auto_now=True)),
            ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ('owner_id', models.PositiveBigIntegerField(db_index=True)),
            ('title', models.CharField(default='新对话', max_length=80)),
            ('encrypted_document', models.TextField(blank=True)),
            ('run_id', models.UUIDField(blank=True, null=True)),
            ('busy_until', models.DateTimeField(blank=True, null=True)),
            ('configuration', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='ai.modelconfiguration')),
        ],
        options={'db_table': 'ai_agent_conversation', 'ordering': ['-updated_at']},
    )]
