from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from ai.security import decrypt
from .models import ChatChannel, Tenant, User


URL = '/api/integration/channels/'


def client_for(user):
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(user)))
    return api


class ChatChannelTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name='one')
        self.admin = User.objects.create_superuser(username='one', tenant=self.tenant)
        self.api = client_for(self.admin)
        self.payload = {'name': '凌隆助手', 'bot_id': 'bot-fixture', 'bot_secret': 'fixture-secret',
                        'is_active': True}

    def test_create_edit_and_disable_revokes_tokens_and_hides_secrets(self):
        result = self.api.post(URL, self.payload, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        result = result.data['data']
        self.assertEqual(result['access_mode'], 'platform')
        self.assertEqual(result['max_concurrency'], 8)
        self.assertEqual(result['status'], 'pending')
        self.assertTrue(result['has_secret'])
        self.assertFalse({'bot_secret', 'client_secret', 'secret_hash'}.intersection(result))
        channel = ChatChannel.objects.select_related('client').get(pk=result['id'])
        self.assertNotEqual(channel.bot_secret, self.payload['bot_secret'])
        self.assertEqual(decrypt(channel.bot_secret), self.payload['bot_secret'])
        self.assertEqual(channel.client.tenant_id, self.tenant.pk)
        original_version = channel.client.credential_version
        path = f'{URL}{channel.pk}/'
        result = self.api.patch(path, {'access_mode': 'allowlist'}, format='json')
        self.assertEqual(result.status_code, 400, result.data)
        channel.connection_state = 'connected'
        channel.reported_at = timezone.now()
        channel.save(update_fields=('connection_state', 'reported_at'))
        self.assertEqual(self.api.get(path).data['data']['status'], 'connected')
        edited = self.api.patch(path, {'name': '只改名称'}, format='json')
        self.assertEqual(edited.data['data']['status'], 'connected')
        updated = self.api.patch(path, {'is_active': False, 'access_mode': 'allowlist',
            'allowed_users': ['employee', 'employee']}, format='json')
        self.assertEqual(updated.data['data']['status'], 'disabled')
        self.assertEqual(updated.data['data']['allowed_users'], ['employee'])
        channel.refresh_from_db()
        self.assertEqual(channel.client.credential_version, original_version + 1)
        self.assertEqual(decrypt(channel.bot_secret), self.payload['bot_secret'])
        self.assertFalse(channel.client.is_active)
        self.assertEqual(self.api.post(f'/api/integration/clients/{channel.client_id}/rotate/', {}, format='json').status_code, 400)

    def test_tenant_and_admin_permissions(self):
        result = self.api.post(URL, self.payload, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        path = URL + str(result.data['data']['id']) + '/'
        other = User.objects.create_superuser(username='two', tenant=Tenant.objects.create(name='two'))
        self.assertEqual(client_for(other).get(URL).data['data'], [])
        self.assertEqual(client_for(other).patch(path, {'is_active': False}, format='json').status_code, 404)
        basic = User.objects.create_user(username='basic', tenant=self.tenant)
        self.assertEqual(client_for(basic).get(URL).status_code, 403)

    def test_channel_concurrency_can_be_scaled_above_twenty(self):
        result = self.api.post(URL, self.payload, format='json')
        path = URL + str(result.data['data']['id']) + '/'
        result = self.api.patch(path, {'max_concurrency': 64}, format='json')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data['data']['max_concurrency'], 64)
        self.assertEqual(self.api.patch(path, {'max_concurrency': 65}, format='json').status_code, 400)
