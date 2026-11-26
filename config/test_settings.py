"""使用真实独立账号模型、内存数据库和同步任务验证独立服务。"""
import os
os.environ.setdefault('DJANGO_SECRET_KEY', 'standalone-tests-only-secret-not-for-deployment-0000000000000000')
from .settings import *
import base64

DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
ALLOWED_HOSTS = ['testserver', 'localhost', '127.0.0.1']
PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
AI_ENABLED = True
AI_ENCRYPTION_KEY = base64.urlsafe_b64encode(b'b' * 32).decode()
AI_ALLOWED_MODEL_HOSTS = ['models.example.com']
CELERY_BROKER_URL = 'memory://'
CELERY_TASK_ALWAYS_EAGER = True

OPS_LOG_ENABLED = False
LOGGING = {}

# 显式测试替身；禁止在生产用进程内计数替代 Redis。
API_RATE_LIMIT_TESTING = True
API_RATE_LIMIT_BACKEND = 'memory'
API_GLOBAL_PER_SECOND = 100000
API_IP_PER_MINUTE = 100000
API_TOKEN_PER_MINUTE = 100000
API_USER_READ_PER_MINUTE = 100000
API_USER_WRITE_PER_MINUTE = 100000

API_USER_BURST_PER_SECOND = 100000

# 熔断真实 Redis 验证由专项显式启用，普通回归不访问网络。
AI_CIRCUIT_ENABLED = False
