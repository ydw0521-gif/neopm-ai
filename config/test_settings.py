"""使用真实独立账号模型、内存数据库和同步任务验证独立服务。"""
import os
os.environ.setdefault('DJANGO_SECRET_KEY', 'standalone-tests-only-secret-not-for-deployment-0000000000000000')
from .settings import *
import base64

DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
ALLOWED_HOSTS = ['testserver', 'localhost', '127.0.0.1']
PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
AI_ENABLED = True
AI_CONTRACT_SIMULATION = False
AI_ENCRYPTION_KEY = base64.urlsafe_b64encode(b'b' * 32).decode()
AI_ALLOWED_MODEL_HOSTS = ['models.example.com']
CELERY_BROKER_URL = 'memory://'
CELERY_TASK_ALWAYS_EAGER = True

OPS_LOG_ENABLED = False
LOGGING = {}
