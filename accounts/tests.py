"""验证独立账号、迁移和文本分析闭环，无原项目依赖及真实模型调用。"""
import json
from unittest.mock import patch
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken
from ai.models import AnalysisTask, ModelConfiguration
from ai.scenarios import CONTRACT_FIELDS
from ai.security import encrypt
from .models import Tenant, User


class StandaloneTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name='独立测试')
        self.user = User.objects.create_user(username='analyst', password='test-pass', tenant=self.tenant)
        self.admin = User.objects.create_superuser(username='admin', password='test-pass', tenant=self.tenant)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(self.user)))
        self.configuration = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='测试模型',
            base_url='https://models.example.com/v1', model='test', encrypted_api_key=encrypt('test-key'))

    def test_service_has_own_auth_and_tenant_profile(self):
        client = APIClient()
        response = client.post('/api/auth/token/', {'username': 'analyst', 'password': 'test-pass'}, format='json')
        self.assertEqual(response.status_code, 200)
        client.credentials(HTTP_AUTHORIZATION='Bearer ' + response.data['access'])
        self.assertEqual(client.get('/api/auth/me/').data['tenant_name'], self.tenant.name)
        self.assertEqual(APIClient().get('/api/ai/').status_code, 401)

    def test_old_business_ids_fail_closed_without_connector(self):
        response = self.client.post('/api/ai/tasks/', {'scenario': 'project_summary',
            'configuration_id': self.configuration.pk, 'source_type': 'track_project', 'source_id': 123,
            'idempotency_key': 'not-authorized'}, format='json')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data['code'], 'business_connector_unavailable')
        self.assertEqual(AnalysisTask.objects.count(), 0)

    def test_contract_api_through_own_accounts_and_task_execution(self):
        fields = {field: None for field in CONTRACT_FIELDS}
        fields['amount'] = {'raw': '100万元', 'source_id': 'text:1', 'quote': '合同金额100万元', 'alternatives': []}
        output = json.dumps({'fields': fields, 'warnings': []}, ensure_ascii=False)
        with patch('ai.services.provider.complete', return_value=(output, {'input_tokens': 10, 'output_tokens': 20})):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post('/api/ai/tasks/', {'scenario': 'contract_extract',
                    'configuration_id': self.configuration.pk, 'text': '合同金额100万元',
                    'idempotency_key': 'standalone-contract'}, format='json')
        self.assertEqual(response.status_code, 202, response.data)
        task = AnalysisTask.objects.get()
        self.assertEqual(task.status, 'succeeded', task.error_message)
        self.assertEqual(task.result['fields']['amount']['normalized'], '1000000')
        self.assertEqual(self.client.get('/api/ai/tasks/%s/' % task.pk).status_code, 200)

    def test_locked_user_and_inactive_tenant_are_rejected(self):
        self.user.is_locked = True
        self.user.save()
        self.assertEqual(self.client.get('/api/ai/').status_code, 403)
        self.user.is_locked = False
        self.user.save()
        self.tenant.is_active = False
        self.tenant.save()
        self.assertEqual(self.client.get('/api/ai/').status_code, 403)

    def test_configuration_still_requires_management_permission(self):
        self.assertEqual(self.client.get('/api/ai/configurations/').status_code, 403)

    def test_health_is_available_without_authentication(self):
        self.assertEqual(APIClient().get('/health/').json()['service'], 'neopm_ai')


class RateLimitSettingsTests(SimpleTestCase):
    """限流的 Redis 地址不能继承 Celery 的非 Redis 传输地址。"""

    def load_settings(self, broker, limiter_url=None):
        import os
        import runpy
        from django.conf import settings
        environment = dict(os.environ, NEOPM_AI_ENV='ci', CELERY_BROKER_URL=broker)
        environment.pop('API_RATE_LIMIT_REDIS_URL', None)
        if limiter_url is not None:
            environment['API_RATE_LIMIT_REDIS_URL'] = limiter_url
        with patch.dict(os.environ, environment, clear=True):
            return runpy.run_path(str(settings.BASE_DIR / 'config' / 'settings.py'))

    def test_non_redis_celery_broker_uses_local_redis_for_protection(self):
        for broker in ('memory://', 'amqp://localhost//'):
            with self.subTest(broker=broker):
                config = self.load_settings(broker)
                self.assertEqual(config['CELERY_BROKER_URL'], broker)
                self.assertEqual(config['API_RATE_LIMIT_REDIS_URL'], 'redis://127.0.0.1:6379/0')
                self.assertEqual(config['API_RATE_LIMIT_BACKEND'], 'redis')

    def test_redis_celery_broker_remains_default_for_protection(self):
        for broker in ('redis://redis:6379/2', 'rediss://redis:6380/1', 'unix:///tmp/redis.sock?db=1'):
            with self.subTest(broker=broker):
                self.assertEqual(self.load_settings(broker)['API_RATE_LIMIT_REDIS_URL'], broker)

    def test_explicit_limiter_url_takes_precedence(self):
        for broker in ('memory://', 'redis://redis:6379/0'):
            with self.subTest(broker=broker):
                self.assertEqual(self.load_settings(broker, 'redis://limiter:6379/3')['API_RATE_LIMIT_REDIS_URL'],
                                 'redis://limiter:6379/3')
