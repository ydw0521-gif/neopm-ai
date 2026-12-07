import json
import os
import socket
from datetime import timedelta
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
LOCAL_MODE = os.environ.get('NEOPM_AI_ENV', 'local') == 'local'
local_path = BASE_DIR / '.local' / 'settings.json'
local = json.loads(local_path.read_text(encoding='utf-8')) if LOCAL_MODE and local_path.is_file() else {}


def option(name, default=None):
    """环境变量优先，本地私有配置次之，不输出配置内容。"""
    return os.environ.get(name, local.get(name, default))


def flag(name, default=False):
    return str(option(name, str(default))).lower() in ('true', '1', 'yes')


OPS_DOCKER_URL = option('OPS_DOCKER_URL', 'unix:///var/run/docker.sock')


SECRET_KEY = option('DJANGO_SECRET_KEY')
if not SECRET_KEY:
    raise ImproperlyConfigured('请先运行 scripts/init_local.py，部署时设置 DJANGO_SECRET_KEY。')
DEBUG = flag('DJANGO_DEBUG', LOCAL_MODE)
ALLOWED_HOSTS = [value.strip() for value in option('DJANGO_ALLOWED_HOSTS', 'localhost,127.0.0.1,[::1]').split(',') if value.strip()]
INSTALLED_APPS = [
    'django.contrib.admin', 'django.contrib.auth', 'django.contrib.contenttypes',
    'django.contrib.sessions', 'django.contrib.messages', 'django.contrib.staticfiles',
    'rest_framework', 'accounts.apps.AccountsConfig', 'ai.apps.AIConfig', 'ops.apps.OpsConfig',
]
MIDDLEWARE = [
    'ops.middleware.RequestLogMiddleware',
    'django.middleware.security.SecurityMiddleware', 'accounts.api_guard.APIGuard',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware', 'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware', 'accounts.password_middleware.PasswordChangeGuard',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware', 'ai.middleware.RequestBoundary',
]
ROOT_URLCONF = 'config.urls'
WSGI_APPLICATION = 'config.wsgi.application'
TEMPLATES = [{'BACKEND': 'django.template.backends.django.DjangoTemplates', 'DIRS': [], 'APP_DIRS': True,
              'OPTIONS': {'context_processors': ['django.template.context_processors.debug',
                  'django.template.context_processors.request', 'django.contrib.auth.context_processors.auth',
                  'django.contrib.messages.context_processors.messages']}}]
AUTH_USER_MODEL = 'accounts.User'
AI_TENANT_MODEL = 'accounts.Tenant'
AI_USER_TENANT_FIELD = 'tenant'
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]
database_engine = option('DB_ENGINE', 'postgresql')
if database_engine == 'postgresql':
    DATABASES = {'default': {'ENGINE': 'django.db.backends.postgresql', 'HOST': option('DB_HOST', '127.0.0.1'),
        'PORT': option('DB_PORT', '5432'), 'NAME': option('DB_NAME', 'neopm_ai'),
        'USER': option('DB_USER', 'postgres'), 'PASSWORD': option('DB_PASSWORD', ''), 'CONN_MAX_AGE': 60}}
elif database_engine == 'sqlite':
    # 仅显式指定时保留 SQLite，供隔离验证或历史数据迁移使用。
    DATABASES = {'default': {'ENGINE': 'config.sqlite_backend', 'NAME': BASE_DIR / '.local' / 'ai.sqlite3',
        'OPTIONS': {'timeout': 30}}}
else:
    raise ImproperlyConfigured('DB_ENGINE 仅支持 postgresql 或显式测试用 sqlite。')
REST_FRAMEWORK = {'DEFAULT_AUTHENTICATION_CLASSES': ['accounts.authentication.JWTAuthentication'],
                  'EXCEPTION_HANDLER': 'config.api_errors.exception_handler',
                  'DEFAULT_PERMISSION_CLASSES': ['rest_framework.permissions.IsAuthenticated']}
SIMPLE_JWT = {'ACCESS_TOKEN_LIFETIME': timedelta(minutes=30), 'REFRESH_TOKEN_LIFETIME': timedelta(hours=8)}
CELERY_BROKER_URL = option('CELERY_BROKER_URL', 'redis://127.0.0.1:6379/0')
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_SERIALIZER = 'json'
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_ALWAYS_EAGER = flag('CELERY_TASK_ALWAYS_EAGER')
CELERY_TASK_EAGER_PROPAGATES = False
CELERY_IMPORTS = ('ai.tasks', 'ai.knowledge.tasks')
AI_ENABLED = flag('AI_ENABLED')
AI_ENCRYPTION_KEY = option('AI_ENCRYPTION_KEY', '')
AI_ALLOWED_MODEL_HOSTS = option('AI_ALLOWED_MODEL_HOSTS', '')
AI_BUSINESS_BACKEND = option('AI_BUSINESS_BACKEND', 'ai.integrations.DisabledBusinessBackend')
LANGUAGE_CODE = 'zh-hans'
TIME_ZONE = 'Asia/Hong_Kong'
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / '.local' / 'static'
DATA_UPLOAD_MAX_MEMORY_SIZE = 55 * 1024 * 1024
SECURE_CONTENT_TYPE_NOSNIFF = True
SESSION_COOKIE_HTTPONLY = True
X_FRAME_OPTIONS = 'DENY'

# 运行日志：文件持久化与可搜索索引使用同一安全格式。
OPS_LOG_ENABLED = flag('OPS_LOG_ENABLED', True)
OPS_LOG_FILE_ENABLED = flag('OPS_LOG_FILE_ENABLED', True)
OPS_LOG_INDEX_ENABLED = flag('OPS_LOG_INDEX_ENABLED', True)
OPS_SYSTEM_NAME = option('OPS_SYSTEM_NAME', 'neopm-ai')
OPS_SERVICE_NAME = option('OPS_SERVICE_NAME', 'ai-service')
OPS_ENVIRONMENT = option('OPS_ENVIRONMENT', 'local' if LOCAL_MODE else 'production')
OPS_INSTANCE_ID = option('OPS_INSTANCE_ID', socket.gethostname())
OPS_LOG_CAPTURE_CONTENT = flag('OPS_LOG_CAPTURE_CONTENT', True)
OPS_LOG_PAYLOAD_MAX_BYTES = max(4096, min(int(option('OPS_LOG_PAYLOAD_MAX_BYTES', 65536)), 262144))
OPS_LOG_DIR = Path(option('OPS_LOG_DIR', str(BASE_DIR / '.local' / 'logs')))
OPS_LOG_RETENTION_DAYS = max(1, min(int(option('OPS_LOG_RETENTION_DAYS', 14)), 365))
OPS_LOG_MAX_BYTES = max(1048576, min(int(option('OPS_LOG_MAX_BYTES', 10485760)), 104857600))
OPS_LOG_BACKUPS = max(1, min(int(option('OPS_LOG_BACKUPS', 5)), 30))
CELERY_WORKER_HIJACK_ROOT_LOGGER = False
CELERY_WORKER_REDIRECT_STDOUTS = False
OPS_LOG_HANDLERS = ['console'] + (['runtime_file'] if OPS_LOG_FILE_ENABLED else []) + (['runtime_index'] if OPS_LOG_INDEX_ENABLED else [])
LOGGING = {
    'version': 1, 'disable_existing_loggers': False,
    'formatters': {'safe_json': {'()': 'ops.logging.SafeJsonFormatter'}},
    'handlers': {
        'console': {'class': 'logging.StreamHandler', 'formatter': 'safe_json'},
        'runtime_file': {'()': 'ops.logging.ProcessFileHandler', 'formatter': 'safe_json'},
        'runtime_index': {'()': 'ops.logging.DatabaseLogHandler'},
    },
    'root': {'handlers': OPS_LOG_HANDLERS, 'level': 'INFO'},
    'loggers': {
        'django': {'handlers': OPS_LOG_HANDLERS, 'level': 'INFO', 'propagate': False},
        # 请求完成由中间件统一记录，避免访问日志重复写入和日志轮询自增。
        'django.server': {'handlers': OPS_LOG_HANDLERS, 'level': 'WARNING', 'propagate': False},
    },
} if OPS_LOG_ENABLED else {}

# 未启用的输出器不实例化，容器可使用只读文件系统，仅输出标准日志。
if OPS_LOG_ENABLED:
    if not OPS_LOG_FILE_ENABLED:
        LOGGING['handlers'].pop('runtime_file')
    if not OPS_LOG_INDEX_ENABLED:
        LOGGING['handlers'].pop('runtime_index')


# 系统接入保护：所有 Web 实例共享 Redis；不设置每日模型或 Token 消耗额度。
API_RATE_LIMIT_BACKEND = 'redis'
# Celery 本地同步模式可使用 memory://；限流始终需要独立可用的 Redis。
API_RATE_LIMIT_REDIS_URL = option(
    'API_RATE_LIMIT_REDIS_URL',
    CELERY_BROKER_URL if CELERY_BROKER_URL.startswith(('redis://', 'rediss://', 'unix://'))
    else 'redis://127.0.0.1:6379/0',
)
API_GLOBAL_PER_SECOND = int(option('API_GLOBAL_PER_SECOND', '200'))
API_IP_PER_MINUTE = int(option('API_IP_PER_MINUTE', '1200'))
API_TOKEN_PER_MINUTE = int(option('API_TOKEN_PER_MINUTE', '20'))
API_USER_BURST_PER_SECOND = int(option('API_USER_BURST_PER_SECOND', '10'))
API_USER_READ_PER_MINUTE = int(option('API_USER_READ_PER_MINUTE', '300'))
API_USER_WRITE_PER_MINUTE = int(option('API_USER_WRITE_PER_MINUTE', '20'))
API_MAX_REQUEST_BYTES = int(option('API_MAX_REQUEST_BYTES', '57671680'))
API_TRUSTED_PROXIES = [value.strip() for value in option('API_TRUSTED_PROXIES', '').split(',') if value.strip()]
INTEGRATION_TOKEN_SECONDS = 900
