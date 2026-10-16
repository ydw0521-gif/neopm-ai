from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('ai', '0004_agentconversation')]
    operations = [
        migrations.CreateModel(name='SimulationReference', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('tenant_id', models.PositiveBigIntegerField(db_index=True)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('updated_at', models.DateTimeField(auto_now=True)),
            ('owner_id', models.PositiveBigIntegerField(db_index=True)),
            ('kind', models.CharField(max_length=50)), ('name', models.CharField(max_length=200)),
            ('metadata', models.JSONField(default=dict)), ('is_active', models.BooleanField(default=True)),
        ], options={'db_table': 'ai_simulation_reference'}),
        migrations.CreateModel(name='SimulationContract', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('tenant_id', models.PositiveBigIntegerField(db_index=True)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('updated_at', models.DateTimeField(auto_now=True)),
            ('owner_id', models.PositiveBigIntegerField(db_index=True)),
            ('number', models.CharField(max_length=80, null=True)), ('status', models.CharField(default='0', max_length=1)),
            ('idempotency_key', models.CharField(max_length=100)), ('payload_hash', models.CharField(max_length=64)),
            ('encrypted_document', models.TextField()),
            ('project', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='ai.simulationreference')),
        ], options={'db_table': 'ai_simulation_contract'}),
        migrations.CreateModel(name='SimulationTerm', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('sequence', models.PositiveIntegerField()), ('encrypted_document', models.TextField()),
            ('contract', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='terms', to='ai.simulationcontract')),
        ], options={'db_table': 'ai_simulation_term'}),
        migrations.AddConstraint(model_name='simulationreference', constraint=models.UniqueConstraint(
            fields=('tenant_id', 'owner_id', 'kind', 'name'), name='ai_sim_reference_scope')),
        migrations.AddConstraint(model_name='simulationcontract', constraint=models.UniqueConstraint(
            fields=('tenant_id', 'idempotency_key'), name='ai_sim_contract_key')),
        migrations.AddConstraint(model_name='simulationcontract', constraint=models.UniqueConstraint(
            fields=('tenant_id', 'number'), name='ai_sim_contract_number')),
        migrations.AddConstraint(model_name='simulationterm', constraint=models.UniqueConstraint(
            fields=('contract', 'sequence'), name='ai_sim_term_sequence')),
    ]
