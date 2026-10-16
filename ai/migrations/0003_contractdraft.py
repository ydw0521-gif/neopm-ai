import uuid
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('ai', '0002_model_output_options')]
    operations = [migrations.CreateModel(name='ContractDraft', fields=[
        ('tenant_id', models.PositiveBigIntegerField(db_index=True)),
        ('created_at', models.DateTimeField(auto_now_add=True)),
        ('updated_at', models.DateTimeField(auto_now=True)),
        ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
        ('owner_id', models.PositiveBigIntegerField(db_index=True)),
        ('target', models.CharField(default='contract', max_length=100)),
        ('project_id', models.PositiveBigIntegerField(blank=True, null=True)),
        ('revision', models.PositiveIntegerField(default=1)),
        ('status', models.CharField(choices=[('draft', '待确认'), ('submitting', '等待业务保存结果'),
                                           ('saved', '已保存业务单据')], default='draft', max_length=20)),
        ('encrypted_document', models.TextField()),
        ('business_record', models.JSONField(default=dict)),
        ('task', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,
                                     related_name='contract_draft', to='ai.analysistask')),
    ], options={'db_table': 'ai_contract_draft'})]
