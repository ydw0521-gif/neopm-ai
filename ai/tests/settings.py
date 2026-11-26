"""Isolated SQLite settings: no customer config, legacy startup signals, Redis or network."""
import base64

SECRET_KEY = 'ai-isolated-test-key-only-never-use-in-deployment-0000000000000000'
INSTALLED_APPS = ['django.contrib.auth', 'django.contrib.contenttypes',
                  'ai.tests.host.apps.FixtureCoreConfig', 'ai.apps.AIConfig', 'rest_framework']
DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
AUTH_USER_MODEL = 'core.User'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
MIGRATION_MODULES = {'core': None}
ROOT_URLCONF = 'ai.tests.urls'
MIDDLEWARE = ['ai.middleware.RequestBoundary', 'ai.tests.host.middleware.DebugImpersonation']
ALLOWED_HOSTS = ['testserver']
USE_TZ = True
TIME_ZONE = 'Asia/Hong_Kong'
PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
AI_ENABLED = True
AI_CONTRACT_SIMULATION = False
AI_ENCRYPTION_KEY = base64.urlsafe_b64encode(b'a' * 32).decode()
AI_ALLOWED_MODEL_HOSTS = ['models.example.com']
AI_MAX_RETRIES = 2
REST_FRAMEWORK = {'DEFAULT_AUTHENTICATION_CLASSES': ['rest_framework_simplejwt.authentication.JWTAuthentication']}

AI_TENANT_MODEL = 'core.Tenant'
AI_USER_TENANT_FIELD = 'tenant_id'
AI_BUSINESS_BACKEND = 'ai.tests.host.business.FixtureBusinessBackend'

LOGGING = {'version': 1, 'disable_existing_loggers': False, 'handlers': {'null': {'class': 'logging.NullHandler'}}, 'loggers': {'neopm.runtime': {'handlers': ['null'], 'propagate': False}}}

# 熔断真实 Redis 验证由专项显式启用，普通回归不访问网络。
AI_CIRCUIT_ENABLED = False
