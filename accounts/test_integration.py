"""系统认证、越权隔离、撤销及限流/容量的隔离回归，不连接真实模型或队列。"""
import base64
import json
import uuid
from datetime import timedelta
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from django.test import TestCase, SimpleTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory
from rest_framework.exceptions import APIException, Throttled
from rest_framework_simplejwt.tokens import AccessToken
from ai.errors import AIError
from ai.models import AnalysisTask, AgentConversation, CallAttempt, ModelConfiguration
from ai.security import encrypt
from ai import services
from .models import Tenant, User, IntegrationClient, ExternalIdentity
from .rate_limits import consume, reset_memory
from .system_auth import SystemAccessToken


class IntegrationTests(TestCase):
    def setUp(self):
        reset_memory()
        self.tenant = Tenant.objects.create(name='集成租户')
        self.admin = User.objects.create_superuser(username='admin', password='fixture', tenant=self.tenant)
        self.management = APIClient()
        self.management.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(self.admin)))
        self.client_id, self.secret = self.register()
        self.token = self.issue()
        self.api = self.caller()
        self.config = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='受控模型',
            base_url='https://models.example.com/v1', model='test', encrypted_api_key=encrypt('fixture-key'))

    def register(self, **extra):
        response = self.management.post('/api/integration/clients/', {'name': '业务系统', **extra}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return response.data['id'], response.data['client_secret']

    def token_response(self, key=None, secret=None, **kwargs):
        key = self.client_id if key is None else key
        secret = self.secret if secret is None else secret
        auth = base64.b64encode((str(key) + ':' + secret).encode()).decode()
        return APIClient().post('/api/integration/token/', 'grant_type=client_credentials',
            content_type='application/x-www-form-urlencoded', HTTP_AUTHORIZATION='Basic ' + auth, **kwargs)

    def issue(self, key=None, secret=None):
        response = self.token_response(key, secret)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['expires_in'], 900)
        self.assertNotIn('refresh_token', response.data)
        self.assertEqual(response['Cache-Control'], 'no-store')
        return response.data['access_token']

    def caller(self, user='external-1', token=None):
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION='Bearer ' + (token or self.token), HTTP_X_EXTERNAL_USER_ID=user)
        return api

    def task(self, api=None, key=None):
        return (api or self.api).post('/api/ai/tasks/', {'scenario': 'contract_extract',
            'configuration_id': self.config.pk, 'text': '合同金额100万元',
            'idempotency_key': key or str(uuid.uuid4())}, format='json')

    def test_custom_scenario_keeps_task_schema_and_model_after_settings_change(self):
        model_url = '/api/ai/default-model/'
        scenarios_url = '/api/ai/scenarios/'
        fields = [{'key': 'issue_count', 'label': '隐患数量', 'type': 'number'}]
        scenario = {'scenario': 'inspection_summary', 'name': '巡检总结', 'output_fields': fields}
        self.assertEqual(self.api.put(model_url, {'configuration_id': self.config.pk}, format='json').status_code, 403)
        self.assertEqual(self.api.post(scenarios_url, scenario, format='json').status_code, 403)
        self.assertEqual(self.management.put(model_url, {'configuration_id': self.config.pk}, format='json').status_code, 200)
        created = self.management.post(scenarios_url, scenario, format='json')
        self.assertEqual(created.status_code, 201, created.data)
        self.assertEqual(self.management.post(scenarios_url, scenario, format='json').status_code, 409)
        catalog = self.api.get(scenarios_url).data['data']
        self.assertIn('inspection_summary', {item['code'] for item in catalog})

        payload = {'scenario': 'inspection_summary', 'text': '发现两处隐患', 'idempotency_key': 'inspection-001'}
        accepted = self.api.post('/api/ai/tasks/', payload, format='json')
        self.assertEqual(accepted.status_code, 202, accepted.data)
        task = AnalysisTask.objects.get(pk=accepted.data['data']['id'])
        self.assertEqual(task.configuration_id, self.config.pk)
        self.assertEqual(task.scenario_version, 1)

        replacement = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='新默认模型',
            base_url=self.config.base_url, model='next', encrypted_api_key=self.config.encrypted_api_key)
        self.assertEqual(self.management.put(model_url, {'configuration_id': replacement.pk}, format='json').status_code, 200)
        fields[0]['type'] = 'string'
        edited = self.management.patch(scenarios_url + 'inspection_summary/', {'output_fields': fields}, format='json')
        self.assertEqual(edited.status_code, 200, edited.data)
        self.assertEqual(edited.data['data']['version'], 2)
        replay = self.api.post('/api/ai/tasks/', payload, format='json')
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertEqual(replay.data['data']['id'], str(task.pk))

        with patch('ai.services.provider.complete', return_value=('{"issue_count": 2}', {})) as model:
            services.run_task(task.pk)
        self.assertEqual(model.call_args.args[0].pk, self.config.pk)
        prompt = json.loads(model.call_args.args[2][1]['content'])
        self.assertEqual(prompt['output_schema'][0]['type'], 'number')
        result = self.api.get(f'/api/ai/tasks/{task.pk}/').data['data']
        self.assertEqual(result['result'], {'issue_count': 2})
        self.assertEqual(result['output_fields'][0]['type'], 'number')

        accepted = self.api.post('/api/ai/tasks/', {**payload, 'idempotency_key': 'inspection-002'}, format='json')
        self.assertEqual(accepted.status_code, 202, accepted.data)
        next_task = AnalysisTask.objects.get(pk=accepted.data['data']['id'])
        self.assertEqual(next_task.configuration_id, replacement.pk)
        self.assertEqual(next_task.scenario_version, 2)
        with patch('ai.services.provider.complete', return_value=('{"issue_count": 2}', {})):
            services.run_task(next_task.pk)
        next_task.refresh_from_db()
        self.assertEqual(next_task.error_code, 'invalid_output')

    def test_secret_is_hashed_and_only_returned_at_creation(self):
        client = IntegrationClient.objects.get(pk=self.client_id)
        self.assertNotEqual(client.secret_hash, self.secret)
        response = self.management.get('/api/integration/clients/')
        self.assertNotIn('client_secret', response.data[0])
        self.assertNotIn('secret_hash', response.data[0])
        self.assertIn('no-store', self.token_response()['Cache-Control'])

    def test_auth_failure_is_tenant_scoped_and_compatible_with_alert_rules(self):
        from ops.alerting import outcome
        with patch('accounts.system_auth.emit') as event:
            self.assertEqual(self.token_response(secret='wrong').status_code, 401)
        self.assertEqual(event.call_args.args[0], 'security.client_auth.failed')
        self.assertEqual(event.call_args.kwargs['tenant_id'], self.tenant.pk)
        self.assertEqual(outcome({'event_code': event.call_args.args[0], 'level': 'WARNING'}), 'failure')
        for code in ('security.client_rate.failed', 'security.entry_rate.failed'):
            self.assertEqual(outcome({'event_code': code, 'level': 'WARNING'}), 'failure')

    def test_invalid_secret_unknown_client_and_bad_basic_are_unauthorized(self):
        for key, secret in ((self.client_id, 'wrong'), (uuid.uuid4(), 'wrong'), ('not-a-uuid', 'wrong')):
            response = self.token_response(key, secret)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.data, {'error': 'invalid_client'})
        response = APIClient().post('/api/integration/token/', 'grant_type=client_credentials',
            content_type='application/x-www-form-urlencoded', HTTP_AUTHORIZATION='Basic ???')
        self.assertEqual(response.status_code, 401)

    def test_unsupported_grant_and_client_chosen_scope_rejected(self):
        response = APIClient().post('/api/integration/token/', 'grant_type=password', content_type='application/x-www-form-urlencoded')
        self.assertEqual(response.status_code, 400)
        response = APIClient().post('/api/integration/token/', 'grant_type=client_credentials&scope=admin', content_type='application/x-www-form-urlencoded')
        self.assertEqual(response.status_code, 400)

    def test_system_identity_maps_without_password_or_admin_rights(self):
        self.assertEqual(self.api.get('/api/ai/').status_code, 200)
        identity = ExternalIdentity.objects.get(client_id=self.client_id, external_id='external-1')
        self.assertFalse(identity.user.has_usable_password())
        self.assertTrue(identity.user.is_integration_identity)
        self.assertFalse(identity.user.is_staff)
        self.assertFalse(identity.user.is_superuser)
        self.assertEqual(self.api.get('/api/ai/').status_code, 200)
        self.assertEqual(ExternalIdentity.objects.count(), 1)

    def test_system_token_cannot_manage_models_clients_ops_or_use_user_profile(self):
        for path in ('/api/ai/configurations/', '/api/ai/model-hosts/', '/api/integration/clients/', '/api/auth/me/', '/api/ops/summary/'):
            response = self.api.get(path)
            self.assertIn(response.status_code, (401, 403, 404), (path, response.status_code))
        self.assertEqual(self.api.put('/api/ai/scenarios/', {}, format='json').status_code, 403)
        self.assertEqual(self.api.get('/api/ai/knowledge/bases/').status_code, 403)

    def test_shadow_identity_cannot_use_regular_user_jwt(self):
        self.api.get('/api/ai/')
        user = ExternalIdentity.objects.get(client_id=self.client_id).user
        token = str(AccessToken.for_user(user))
        self.assertEqual(self.caller(token=token).get('/api/ai/').status_code, 401)

    def test_missing_external_user_or_wrong_tenant_does_not_create_identity(self):
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION='Bearer ' + self.token)
        self.assertEqual(api.get('/api/ai/').status_code, 403)
        self.assertEqual(self.api.get('/api/ai/', HTTP_TENANT_ID='999999').status_code, 403)
        self.assertEqual(ExternalIdentity.objects.count(), 0)

    def test_invalid_audience_expired_token_and_no_refresh(self):
        token = SystemAccessToken(self.token)
        token['aud'] = 'other-service'
        self.assertEqual(self.caller(token=str(token)).get('/api/ai/').status_code, 401)
        token = SystemAccessToken(self.token)
        token.set_exp(lifetime=timedelta(seconds=-1))
        self.assertEqual(self.caller(token=str(token)).get('/api/ai/').status_code, 401)
        response = APIClient().post('/api/auth/token/refresh/', {'refresh': self.token}, format='json')
        self.assertEqual(response.status_code, 401)

    def test_rotation_revokes_old_secret_and_existing_tokens(self):
        response = self.management.post(f'/api/integration/clients/{self.client_id}/rotate/', {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.api.get('/api/ai/').status_code, 401)
        self.assertEqual(self.token_response().status_code, 401)
        fresh = self.issue(secret=response.data['client_secret'])
        self.assertEqual(self.caller(token=fresh).get('/api/ai/').status_code, 200)

    def test_disable_reenable_does_not_revive_old_token(self):
        url = f'/api/integration/clients/{self.client_id}/'
        self.assertEqual(self.management.patch(url, {'is_active': False}, format='json').status_code, 200)
        self.assertEqual(self.api.get('/api/ai/').status_code, 401)
        self.assertEqual(self.token_response().status_code, 401)
        self.management.patch(url, {'is_active': True}, format='json')
        self.assertEqual(self.api.get('/api/ai/').status_code, 401)
        fresh = self.issue()
        self.assertEqual(self.caller(token=fresh).get('/api/ai/').status_code, 200)

    def test_external_user_and_inactive_tenant_revocation(self):
        self.api.get('/api/ai/')
        ExternalIdentity.objects.filter(client_id=self.client_id).update(is_active=False)
        self.assertEqual(self.api.get('/api/ai/').status_code, 403)
        self.tenant.is_active = False
        self.tenant.save()
        self.assertEqual(self.token_response().status_code, 401)

    def test_scope_changes_apply_to_existing_tokens(self):
        IntegrationClient.objects.filter(pk=self.client_id).update(scopes=['analysis'])
        self.assertEqual(self.api.get('/api/ai/agent/options/').status_code, 403)
        self.assertEqual(self.api.get('/api/ai/tasks/').status_code, 200)
        self.assertEqual(self.api.post('/api/ai/knowledge/query/', {'query': '规则'}, format='json').status_code, 403)
        self.assertEqual(self.api.post(f'/api/ai/contracts/drafts/{uuid.uuid4()}/confirm/', {}, format='json').status_code, 404)

    def test_knowledge_query_available_without_management_rights(self):
        with patch('ai.knowledge.services.search', return_value=[]):
            result = self.api.post('/api/ai/knowledge/query/', {'query': '规则'}, format='json')
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(self.api.get('/api/ai/knowledge/bases/').status_code, 403)

    def test_external_users_cannot_read_each_others_tasks_or_conversations(self):
        result = self.task()
        self.assertEqual(result.status_code, 202, result.data)
        other = self.caller(user='external-2')
        self.assertEqual(other.get(f'/api/ai/tasks/{result.data["data"]["id"]}/').status_code, 404)
        self.assertEqual(len(other.get('/api/ai/tasks/').data['data']), 0)
        conversation = self.api.post('/api/ai/agent/conversations/', {}, format='json')
        self.assertEqual(conversation.status_code, 201, conversation.data)
        record = AgentConversation.objects.get()
        self.assertEqual(other.get(f'/api/ai/agent/conversations/{record.pk}/').status_code, 404)

    def test_same_external_id_in_different_systems_has_different_owner(self):
        self.api.get('/api/ai/')
        key, secret = self.register()
        other = self.caller(token=self.issue(key, secret))
        self.assertEqual(other.get('/api/ai/').status_code, 200)
        identities = list(ExternalIdentity.objects.filter(external_id='external-1'))
        self.assertEqual(len(identities), 2)
        self.assertNotEqual(identities[0].user_id, identities[1].user_id)

    def test_admin_tenant_cannot_manage_another_tenant_clients(self):
        other = Tenant.objects.create(name='另一租户')
        self.assertEqual(self.management.get(f'/api/integration/clients/{self.client_id}/', HTTP_TENANT_ID=str(other.pk)).status_code, 404)
        result = self.management.patch(f'/api/integration/clients/{self.client_id}/', {'tenant': other.pk}, format='json')
        self.assertEqual(result.status_code, 400)

    def test_read_limit_shared_across_tokens_and_external_users(self):
        IntegrationClient.objects.filter(pk=self.client_id).update(read_per_minute=1)
        fresh = self.issue()
        self.assertEqual(self.api.get('/api/ai/').status_code, 200)
        rejected = self.caller(user='external-2', token=fresh).get('/api/ai/')
        self.assertEqual(rejected.status_code, 429)
        self.assertIn('Retry-After', rejected)
        self.assertEqual(ExternalIdentity.objects.count(), 1)

    def test_write_and_read_limits_are_separate(self):
        IntegrationClient.objects.filter(pk=self.client_id).update(write_per_minute=1)
        self.assertEqual(self.task().status_code, 202)
        with patch('ai.services.collect') as parse:
            result = self.task()
        self.assertEqual(result.status_code, 429)
        parse.assert_not_called()
        self.assertEqual(self.api.get('/api/ai/tasks/').status_code, 200)

    def test_queue_limit_shared_between_users_but_idempotent_reuse_allowed(self):
        IntegrationClient.objects.filter(pk=self.client_id).update(max_pending=1)
        first = self.task(key='same')
        self.assertEqual(first.status_code, 202)
        again = self.task(key='same')
        self.assertEqual(again.status_code, 200, again.data)
        with patch('ai.services.collect') as parse:
            rejected = self.task(api=self.caller(user='external-2'))
        parse.assert_not_called()
        self.assertEqual(rejected.status_code, 429, rejected.data)
        self.assertIn('Retry-After', rejected)
        self.assertEqual(AnalysisTask.objects.count(), 1)

    def test_system_model_concurrency_is_shared_across_configurations(self):
        self.api.get('/api/ai/')
        identity = ExternalIdentity.objects.get(client_id=self.client_id)
        IntegrationClient.objects.filter(pk=self.client_id).update(max_concurrency=1)
        other = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='另一个模型',
            base_url='https://models.example.com/v1', model='test', encrypted_api_key=encrypt('fixture-key'))
        CallAttempt.objects.create(owner_id=identity.user_id, tenant_id=self.tenant.pk, configuration=other,
            deadline_at=timezone.now()+timedelta(minutes=1))
        with patch('ai.services.provider.complete') as model:
            with self.assertRaises(AIError) as rejected:
                services.invoke(self.config.pk, self.tenant.pk, identity.user_id, [])
        self.assertEqual(rejected.exception.code, 'concurrency_limit')
        model.assert_not_called()

    def test_busy_system_tasks_are_delayed_without_holding_worker(self):
        first = self.task()
        identity = ExternalIdentity.objects.get(client_id=self.client_id)
        IntegrationClient.objects.filter(pk=self.client_id).update(max_concurrency=1)
        AnalysisTask.objects.filter(pk=first.data['data']['id']).update(status=AnalysisTask.RUNNING)
        second = self.task(api=self.caller(user='external-2'))
        with patch('ai.services.enqueue') as enqueue:
            with self.captureOnCommitCallbacks(execute=True):
                services.run_task(second.data['data']['id'])
        enqueue.assert_called_once_with(second.data['data']['id'], countdown=5)
        self.assertEqual(AnalysisTask.objects.get(pk=second.data['data']['id']).status, AnalysisTask.PENDING)

    def test_disabled_system_pending_task_never_calls_model(self):
        result = self.task()
        IntegrationClient.objects.filter(pk=self.client_id).update(is_active=False)
        with patch('ai.services.provider.complete') as model:
            services.run_task(result.data['data']['id'])
        model.assert_not_called()
        self.assertEqual(AnalysisTask.objects.get().error_code, 'integration_unavailable')

    def test_limits_cannot_be_zero_or_excessively_large(self):
        for field in ('read_per_minute', 'write_per_minute', 'max_concurrency', 'max_pending', 'burst_per_second'):
            self.assertEqual(self.management.patch(f'/api/integration/clients/{self.client_id}/', {field: 0}, format='json').status_code, 400)
        self.assertEqual(self.management.post('/api/integration/clients/', {'name': 'bad', 'scopes': ['admin']}, format='json').status_code, 400)

    @override_settings(API_TOKEN_PER_MINUTE=1)
    def test_token_endpoint_ip_limited_before_credential_checks(self):
        self.assertEqual(self.token_response().status_code, 200)
        with patch('accounts.integration_views.check_password') as verify:
            result = self.token_response()
        self.assertEqual(result.status_code, 429)
        verify.assert_not_called()
        self.assertIn('Retry-After', result)

    @override_settings(API_RATE_LIMIT_BACKEND='redis')
    def test_redis_failure_rejects_requests_without_running_business(self):
        with patch('accounts.rate_limits.redis_connection', side_effect=OSError('private connection information')):
            result = self.api.get('/api/ai/')
        self.assertEqual(result.status_code, 503)
        self.assertNotIn('private', result.content.decode())

    def test_oversized_token_request_rejected_before_parsing(self):
        response = APIClient().post('/api/integration/token/', 'x'*4097, content_type='application/x-www-form-urlencoded')
        self.assertEqual(response.status_code, 413)

    def test_admin_login_remains_available(self):
        response = APIClient().post('/api/auth/token/', {'username': 'admin', 'password': 'fixture'}, format='json')
        self.assertEqual(response.status_code, 200)


@override_settings(API_RATE_LIMIT_BACKEND='memory', API_RATE_LIMIT_TESTING=True)
class LimiterTests(SimpleTestCase):
    def setUp(self):
        reset_memory()

    def test_concurrent_requests_cannot_exceed_bucket_capacity(self):
        def attempt(_):
            try:
                consume([('shared-system', 5, 60)])
                return True
            except Throttled:
                return False
        with ThreadPoolExecutor(max_workers=20) as pool:
            self.assertEqual(sum(pool.map(attempt, range(40))), 5)

    def test_rejection_does_not_consume_other_buckets(self):
        consume([('full', 1, 60)])
        with self.assertRaises(Throttled):
            consume([('unused', 1, 60), ('full', 1, 60)])
        consume([('unused', 1, 60)])

    def test_refill_and_retry_after(self):
        with patch('accounts.rate_limits.time.monotonic', return_value=100):
            consume([('refill', 1, 60)])
            with self.assertRaises(Throttled) as failure:
                consume([('refill', 1, 60)])
            self.assertEqual(failure.exception.wait, 60)
        with patch('accounts.rate_limits.time.monotonic', return_value=160):
            consume([('refill', 1, 60)])

    @override_settings(API_RATE_LIMIT_TESTING=False)
    def test_memory_backend_cannot_silently_run_in_production(self):
        with self.assertRaises(APIException) as failure:
            consume([('production', 1, 60)])
        self.assertEqual(failure.exception.status_code, 503)

    def test_forwarded_ip_only_trusted_from_registered_proxies(self):
        from .api_guard import client_ip
        request = APIRequestFactory().get('/', REMOTE_ADDR='10.0.0.2', HTTP_X_FORWARDED_FOR='203.0.113.8')
        self.assertEqual(client_ip(request), '10.0.0.2')
        with override_settings(API_TRUSTED_PROXIES=['10.0.0.0/8']):
            self.assertEqual(client_ip(request), '203.0.113.8')


# Redis 验证显式启用，只访问本轮随机命名且自动过期的键。
import os
import hashlib
from unittest import skipUnless
from urllib.parse import urlsplit


@skipUnless(os.environ.get('API_REDIS_TEST_URL'), 'Redis 验证需显式设置 API_REDIS_TEST_URL')
class RedisLimiterTests(SimpleTestCase):
    def setUp(self):
        self.url = os.environ['API_REDIS_TEST_URL']
        if urlsplit(self.url).hostname not in ('127.0.0.1', 'localhost', '::1'):
            self.fail('仅允许本机 Redis 验证')
        self.scope = 'integration-test:' + uuid.uuid4().hex
        self.keys = []
        self.override = override_settings(API_RATE_LIMIT_BACKEND='redis', API_RATE_LIMIT_REDIS_URL=self.url)
        self.override.enable()
        self.addCleanup(self.override.disable)
        from .rate_limits import redis_connection
        self.redis = redis_connection(self.url)
        self.addCleanup(self.cleanup_keys)

    def key(self, suffix):
        scope = self.scope + ':' + suffix
        key = 'neopm:rate:' + hashlib.sha256(scope.encode()).hexdigest()
        self.keys.append(key)
        return scope, key

    def cleanup_keys(self):
        if self.keys:
            self.redis.delete(*self.keys)

    def test_real_lua_is_atomic_across_concurrent_connections(self):
        scope, key = self.key('atomic')
        def attempt(_):
            try:
                consume([(scope, 5, 3600)])
                return True
            except Throttled:
                return False
        with ThreadPoolExecutor(max_workers=20) as pool:
            self.assertEqual(sum(pool.map(attempt, range(40))), 5)
        self.assertGreater(self.redis.pttl(key), 0)

    def test_real_lua_rejection_preserves_other_buckets_and_refills(self):
        full, full_key = self.key('full')
        free, _ = self.key('free')
        consume([(full, 1, 60)])
        with self.assertRaises(Throttled) as rejected:
            consume([(free, 1, 60), (full, 1, 60)])
        self.assertGreater(rejected.exception.wait, 0)
        consume([(free, 1, 60)])
        now = self.redis.time()
        self.redis.hset(full_key, mapping={'tokens': '0', 'at': str(now[0]*1000-60001)})
        consume([(full, 1, 60)])
