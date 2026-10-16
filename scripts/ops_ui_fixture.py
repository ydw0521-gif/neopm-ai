"""创建/清理真实 UI 联调所需空租户，不生成模型配置或调用。"""
import argparse
import json
import os
from pathlib import Path
import sys

base = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(base))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django
django.setup()
from accounts.models import Tenant, User
from ai.models import AnalysisTask, CallAttempt, ModelConfiguration, ScenarioSetting

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('action', choices=['create', 'cleanup'])
action = parser.parse_args().action
fixture = base / '.local' / 'ops-ui-fixture.json'
if action == 'create':
    if fixture.exists():
        raise SystemExit('已有测试租户记录，请先检查或清理。')
    tenant = Tenant.objects.create(name='运维界面联调租户（临时）')
    fixture.write_text(json.dumps({'id': tenant.pk, 'name': tenant.name}, ensure_ascii=False), encoding='utf-8')
    print('已创建临时联调租户。')
else:
    data = json.loads(fixture.read_text(encoding='utf-8'))
    tenant = Tenant.objects.get(pk=data['id'], name=data['name'])
    # 如已产生业务数据则停止，不级联删除真实数据。
    if any(model.objects.filter(tenant_id=tenant.pk).exists() for model in [User, ModelConfiguration, ScenarioSetting, AnalysisTask, CallAttempt]):
        raise SystemExit('测试租户已有业务数据，需人工检查。')
    tenant.delete()
    fixture.unlink()
    print('已清理无业务数据的临时租户。')
