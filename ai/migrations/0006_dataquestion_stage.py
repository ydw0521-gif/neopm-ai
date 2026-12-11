from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('ai', '0005_scenariosetting_workflow_scenarioexecution_and_more')]

    operations = [
        migrations.AddField(
            model_name='dataquestion', name='stage',
            field=models.CharField(default='preparing', max_length=32),
        ),
    ]
