import json
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Tenant, User
from ai import model_hosts, provider
from ai.errors import AIError
from ai.models import ModelConfiguration, ModelServiceHost
from ai.security import encrypt
from ai.services import invoke


class ModelHostTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name='域名租户')
        self.other_tenant = Tenant.objects.create(name='其他域名租户')
        self.admin = User.objects.create_superuser(username='host-admin', password='fixture', tenant=self.tenant)
        self.user = User.objects.create_user(username='host-user', tenant=self.tenant)
        self.other = User.objects.create_user(username='host-other', tenant=self.other_tenant)
        self.client = self.client_for(self.admin)
        self.host = 'custom-models.example.org'

    def client_for(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(user)))
        return client

    def save(self, **values):
        return self.client.post('/api/ai/model-hosts/', {'hostname': self.host, **values}, format='json')

    def config(self, protocol='chat_completions'):
        return ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='host-config',
            protocol=protocol, base_url='https://' + self.host + '/v1', model='fixture', encrypted_api_key=encrypt('fixture-secret'))

    def test_auth_and_role_checks(self):
        self.assertEqual(APIClient().get('/api/ai/model-hosts/').status_code, 401)
        user_client = self.client_for(self.user)
        self.assertEqual(user_client.get('/api/ai/model-hosts/').status_code, 403)
        self.assertEqual(user_client.post('/api/ai/model-hosts/', {'hostname': self.host}, format='json').status_code, 403)
        self.user.user_permissions.add(Permission.objects.get(codename='manage_knowledge'))
        self.assertEqual(user_client.get('/api/ai/model-hosts/').status_code, 200)
        self.user.user_permissions.clear()
        self.assertEqual(user_client.get('/api/ai/model-hosts/').status_code, 403)
        self.user.user_permissions.add(Permission.objects.get(codename='manage_ai'))
        self.assertEqual(user_client.get('/api/ai/model-hosts/').status_code, 200)

    def test_presets_work_without_deployment_configuration(self):
        with override_settings(AI_ALLOWED_MODEL_HOSTS=''):
            for preset in model_hosts.PRESETS:
                self.assertEqual(provider.endpoint(preset['base_url'], resolve=False, tenant_id=self.tenant.pk)[0], preset['hostname'])
        result = self.client.get('/api/ai/model-hosts/').data['data']
        self.assertEqual(len(result['presets']), 3)

    def test_custom_domain_is_live_and_scoped_to_tenant(self):
        with self.assertRaises(AIError):
            provider.endpoint('https://' + self.host + '/v1', resolve=False, tenant_id=self.tenant.pk)
        self.assertEqual(self.save().status_code, 201)
        self.assertEqual(provider.endpoint('https://' + self.host + '/v1', resolve=False, tenant_id=self.tenant.pk)[0], self.host)
        with self.assertRaises(AIError):
            provider.endpoint('https://' + self.host + '/v1', resolve=False, tenant_id=self.other_tenant.pk)
        with self.assertRaises(AIError):
            provider.endpoint('https://' + self.host + '/v1', resolve=False)
        with self.assertRaises(AIError):
            provider.endpoint('https://sub.' + self.host + '/v1', resolve=False, tenant_id=self.tenant.pk)

    def test_disabled_custom_domain_blocks_next_gateway_call(self):
        self.save()
        config = self.config()
        with patch('ai.services.provider.complete', return_value=('ok', {'input_tokens': 1, 'output_tokens': 1})):
            self.assertEqual(invoke(config.pk, self.tenant.pk, self.user.pk, []), 'ok')
        self.assertEqual(self.save(is_enabled=False).status_code, 200)
        with patch('ai.services.provider.complete') as complete:
            with self.assertRaises(AIError):
                invoke(config.pk, self.tenant.pk, self.user.pk, [])
            complete.assert_not_called()
        self.save(is_enabled=True)
        self.assertTrue(model_hosts.is_allowed(self.host, self.tenant.pk))

    def test_disabled_preset_and_deployment_hosts_do_not_fall_back(self):
        for host in ('api.deepseek.com', 'models.example.com'):
            self.client.post('/api/ai/model-hosts/', {'hostname': host, 'is_enabled': False}, format='json')
            with self.assertRaises(AIError):
                provider.endpoint('https://' + host + '/v1', resolve=False, tenant_id=self.tenant.pk)
            self.assertTrue(model_hosts.is_allowed(host, self.other_tenant.pk))

    def test_urls_normalize_and_duplicates_update_single_record(self):
        first = self.save(hostname='https://Custom-Models.Example.org/v1', label='自定义服务')
        self.assertEqual(first.status_code, 201, first.data)
        second = self.save(hostname='CUSTOM-MODELS.EXAMPLE.ORG', is_enabled=False)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(ModelServiceHost.objects.filter(tenant_id=self.tenant.pk).count(), 1)

    def test_invalid_hosts_and_forged_identity_are_rejected(self):
        for host in ('localhost', '127.0.0.1', '192.168.1.5', '*.example.org', 'https://user:secret@example.org/v1',
                     'https://example.org:8443/v1', 'http://example.org', 'https://example.org/v1?key=secret', 'example.org/path'):
            self.assertEqual(self.save(hostname=host).status_code, 400, host)
        self.assertEqual(self.save(tenant_id=self.other_tenant.pk).status_code, 400)
        self.assertEqual(self.client_for(self.user).get('/api/ai/model-hosts/', HTTP_TENANT_ID=str(self.other_tenant.pk)).status_code, 403)

    def test_dynamic_domains_still_reject_private_or_mixed_dns(self):
        self.save()
        for ips in (['127.0.0.1'], ['169.254.169.254'], ['10.0.0.1'], ['8.8.8.8', '192.168.1.2']):
            with patch('ai.provider.socket.getaddrinfo', return_value=[(2, 1, 6, '', (ip, 443)) for ip in ips]):
                with self.assertRaises(AIError):
                    provider.endpoint('https://' + self.host + '/v1', tenant_id=self.tenant.pk)
        with patch('ai.provider.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('8.8.8.8', 443))]):
            self.assertEqual(provider.endpoint('https://' + self.host + '/v1', tenant_id=self.tenant.pk)[2], '8.8.8.8')

    def test_chat_and_embedding_configuration_share_live_authorization(self):
        chat = {'name': '聊天', 'base_url': 'https://' + self.host + '/v1', 'model': 'fixture', 'api_key': 'fixture-secret'}
        embedding = {**chat, 'name': '向量', 'dimensions': 3}
        self.assertEqual(self.client.post('/api/ai/configurations/', chat, format='json').status_code, 400)
        self.assertEqual(self.client.post('/api/ai/knowledge/embeddings/', embedding, format='json').status_code, 400)
        self.save()
        self.assertEqual(self.client.post('/api/ai/configurations/', chat, format='json').status_code, 201)
        self.assertEqual(self.client.post('/api/ai/knowledge/embeddings/', embedding, format='json').status_code, 201)

    def test_embedding_transport_passes_trusted_tenant(self):
        self.save()
        config = self.config(protocol='embeddings')
        with patch('ai.provider.endpoint', side_effect=AIError('fixture', '已到达域名验证')) as endpoint:
            with self.assertRaises(AIError):
                provider.embed(config, 'fixture-secret', {'input': ['测试'], 'dimensions': 3})
        self.assertEqual(endpoint.call_args.kwargs['tenant_id'], self.tenant.pk)
