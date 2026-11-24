"""显式连接本机预建隔离 PostgreSQL 验证库，不在 AI 业务库运行测试。"""
import json
import os
from pathlib import Path
from .contract_test_settings import *

path = Path(os.environ.get('AI_POSTGRES_TEST_CONNECTION', str(BASE_DIR / '.local/postgres-migration/connection.json')))
parameters = json.loads(path.read_text(encoding='utf-8'))
if parameters.get('HOST') != '127.0.0.1' or str(parameters.get('PORT')) != '5434' or parameters.get('NAME') != 'neopm_ai':
    raise RuntimeError('PostgreSQL tests require the dedicated local AI connection.')
DATABASES = {'default': {**parameters, 'CONN_MAX_AGE': 0,
    'TEST': {'NAME': 'neopm_ai_validation'}}}
