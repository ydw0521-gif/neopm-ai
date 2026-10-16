"""请求/响应诊断与安全边界：真实 DRF 请求、受控 HTTPS 传输，不访问模型。"""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import uuid
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from accounts.models import Tenant, User
from ai import provider
from ai.errors import AIError
from ops.events import emit, log_context
from ops.exchanges import capture_exchange
from ops.models import RuntimeLog
from ops.tests import indexed_events
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken


class CaptureTests(SimpleTestCase):
    def test_credentials_and_reasoning_are_removed_but_business_content_remains(self):
        snapshot = capture_exchange(request={'body': {'api_key': 'known-secret-value', 'text': '合同总价100万元',
            'headers': {'Authorization': 'Bearer abc-token', 'Cookie': 'session=secret'}, 'password': 'login-secret'}},
            response={'body': {'message': 'provider echoed known-secret-value',
                'reasoning_content': 'private-model-thoughts', 'choices': [{'message': {'content': '最终合同总价100万元'}}]}})
        encoded = json.dumps(snapshot, ensure_ascii=False)
        for secret in ['known-secret-value', 'abc-token', 'session=secret', 'login-secret', 'private-model-thoughts']:
            self.assertNotIn(secret, encoded)
        self.assertIn('合同总价100万元', encoded)

    def test_credentials_in_free_text_and_json_strings_are_redacted(self):
        snapshot = capture_exchange(response={'body': 'Bearer abc.def ghi password=my-password api_key=my-key sk-1234567890abc eyJabc.def.ghi'})
        text = json.dumps(snapshot)
        for value in ['abc.def', 'my-password', 'my-key', 'sk-1234567890abc', 'eyJabc.def.ghi']:
            self.assertNotIn(value, text)

    @override_settings(OPS_LOG_PAYLOAD_MAX_BYTES=4096)
    def test_large_unicode_and_escaped_content_are_bounded_and_marked(self):
        snapshot = capture_exchange(request={'body': {'text': '合同\x00' * 10000}}, response={'body': 'x' * 10000})
        self.assertLessEqual(len(json.dumps(snapshot, ensure_ascii=False).encode('utf-8')), 4096)
        self.assertTrue(snapshot['capture']['truncated'])

    @override_settings(OPS_LOG_CAPTURE_CONTENT=False)
    def test_deployment_can_disable_bodies_but_keeps_target_and_status(self):
        snapshot = capture_exchange(request={'method': 'POST', 'url': '/api/ai/tasks/', 'body': 'private-contract'}, response={'status': 400, 'body': 'private-result'})
        self.assertNotIn('private-contract', json.dumps(snapshot))
        self.assertNotIn('private-result', json.dumps(snapshot))
        self.assertEqual(snapshot['response']['status'], 400)
        self.assertFalse(snapshot['capture']['body_enabled'])

    def test_nested_cycles_and_unsupported_objects_cannot_break_capture(self):
        body = {'object': object()}; body['recursive'] = body
        snapshot = capture_exchange(request={'body': body})
        self.assertTrue(snapshot['capture']['truncated'])
        json.dumps(snapshot)

    def test_url_credentials_and_overlapping_echoed_secrets_are_masked(self):
        snapshot = capture_exchange(request={'url': 'https://account:my-pass@example.com/v1?token=query-secret'},
            response={'body': 'prefix-secret-long and prefix-secret'}, secrets=['prefix-secret', 'prefix-secret-long'])
        encoded = json.dumps(snapshot)
        for value in ['my-pass', 'query-secret', 'prefix-secret', '-long']:
            self.assertNotIn(value, encoded)


class ExchangeIntegrationTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name='诊断租户')
        self.other = Tenant.objects.create(name='其他租户')
        self.user = User.objects.create_user(username='diagnostics', tenant=self.tenant, is_superuser=True)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(self.user)))

    def test_http_validation_failure_contains_request_response_and_searchable_body(self):
        with indexed_events():
            response = self.client.post('/api/ai/tasks/', {'scenario': 'not_a_scenario', 'text': '诊断合同搜索样本', 'api_key': 'never-index-key'}, format='json')
        self.assertEqual(response.status_code, 400)
        record = RuntimeLog.objects.get(event_code='http.completed')
        self.assertEqual(record.metadata['exchange']['request']['body']['text'], '诊断合同搜索样本')
        self.assertEqual(record.metadata['exchange']['response']['status'], 400)
        self.assertIn('scenario', record.metadata['exchange']['response']['body'])
        self.assertNotIn('never-index-key', record.search_text)
        result = self.client.get('/api/ops/logs/?q=诊断合同搜索样本')
        self.assertEqual(result.data['data']['total'], 1)
        # 列表不分发大正文，进入详情才读取。
        self.assertNotIn('exchange', result.data['data']['items'][0]['metadata'])
        detail = self.client.get('/api/ops/logs/%s/' % record.pk).data['data']
        self.assertTrue(detail['exchange']['request']['body'])
        self.assertIn('POST /api/ai/tasks/', detail['request_summary'])

    def test_multipart_keeps_file_metadata_without_file_bytes(self):
        upload = SimpleUploadedFile('合同.txt', b'private-binary-test-file-content', content_type='text/plain')
        with indexed_events():
            self.client.post('/api/ai/tasks/', {'scenario': 'not_a_scenario', 'files': upload, 'text': '上传说明'}, format='multipart')
        snapshot = RuntimeLog.objects.get(event_code='http.completed').metadata['exchange']
        self.assertNotIn('private-binary-test-file-content', json.dumps(snapshot))
        file = snapshot['request']['body']['files'][0]
        self.assertEqual(file['file_name'], '合同.txt')
        self.assertEqual(file['size'], len(b'private-binary-test-file-content'))

    def test_invalid_json_does_not_break_error_response_or_record_raw_body(self):
        with indexed_events():
            response = self.client.generic('POST', '/api/ai/tasks/', b'{invalid-password-secret', content_type='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('invalid-password-secret', RuntimeLog.objects.get(event_code='http.completed').search_text)

    def test_authentication_tokens_and_denied_tenant_bodies_are_not_captured(self):
        with indexed_events():
            self.client.post('/api/auth/token/', {'username': 'unknown', 'password': 'auth-private-body'}, format='json')
            self.client.post('/api/ai/tasks/', {'text': 'unauthorized-contract'}, format='json', HTTP_TENANT_ID='999999')
        records = list(RuntimeLog.objects.all())
        encoded = json.dumps([row.metadata for row in records], ensure_ascii=False)
        self.assertNotIn('auth-private-body', encoded)
        self.assertNotIn('unauthorized-contract', encoded)

    def test_model_request_response_are_paired_without_reasoning_or_credentials(self):
        attempt = str(uuid.uuid4())
        body = {'choices': [{'message': {'content': '模型返回的合同金额100万元', 'reasoning_content': 'private-thoughts'}, 'finish_reason': 'stop'}], 'usage': {'prompt_tokens': 5, 'completion_tokens': 10}}
        connection = MagicMock()
        response = connection.getresponse.return_value
        response.status = 200
        response.read1.side_effect = [json.dumps(body).encode(), b'']
        configuration = SimpleNamespace(base_url='https://models.example.com/v1', model='diagnostic-model', connect_timeout=1, response_timeout=30, max_output_tokens=4096)
        with indexed_events(), log_context(tenant_id=self.tenant.pk, actor_id=self.user.pk, source='model', attempt_id=attempt):
            with patch('ai.provider.endpoint', return_value=('models.example.com', 443, '8.8.8.8', '/v1/chat/completions')), patch('ai.provider.PinnedHTTPSConnection', return_value=connection):
                content, _ = provider.complete(configuration, 'actual-plaintext-api-key', [{'role': 'user', 'content': '发送合同总价100万元'}])
        self.assertEqual(content, '模型返回的合同金额100万元')
        record = RuntimeLog.objects.get(event_code='model.response')
        detail = self.client.get('/api/ops/logs/%s/' % record.pk).data['data']
        self.assertEqual(detail['exchange']['request']['body']['messages'][0]['content'], '发送合同总价100万元')
        self.assertEqual(detail['exchange']['response']['body']['choices'][0]['message']['content'], content)
        encoded = json.dumps(detail, default=str, ensure_ascii=False)
        self.assertNotIn('private-thoughts', encoded)
        self.assertNotIn('actual-plaintext-api-key', encoded)
        self.assertEqual(detail['metadata']['attempt_id'], attempt)

    def test_provider_error_keeps_original_diagnostic_without_echoed_key(self):
        connection = MagicMock(); response = connection.getresponse.return_value
        response.status = 401
        response.read1.side_effect = [b'{"error":{"message":"rejected echoed-secret-key", "code":"invalid_key"}}', b'']
        configuration = SimpleNamespace(base_url='https://models.example.com', model='test', connect_timeout=1, response_timeout=30, max_output_tokens=2048)
        with indexed_events(), log_context(tenant_id=self.tenant.pk, source='model'):
            with patch('ai.provider.endpoint', return_value=('models.example.com', 443, '8.8.8.8', '/chat/completions')), patch('ai.provider.PinnedHTTPSConnection', return_value=connection):
                with self.assertRaises(AIError):
                    provider.complete(configuration, 'echoed-secret-key', [])
        record = RuntimeLog.objects.get(event_code='model.response')
        self.assertEqual(record.metadata['exchange']['response']['status'], 401)
        self.assertIn('invalid_key', record.search_text)
        self.assertNotIn('echoed-secret-key', record.search_text)

    def test_pairing_never_merges_other_attempts_or_other_tenants(self):
        attempt, other_attempt = str(uuid.uuid4()), str(uuid.uuid4())
        with indexed_events():
            emit('model.request', source='model', tenant_id=self.tenant.pk, attempt_id=attempt,
                 exchange=capture_exchange(request={'method': 'POST', 'body': 'correct request'}))
            emit('model.request', source='model', tenant_id=self.tenant.pk, attempt_id=other_attempt,
                 exchange=capture_exchange(request={'body': 'other retry'}))
            emit('model.response', source='model', tenant_id=self.other.pk, attempt_id=attempt,
                 exchange=capture_exchange(response={'status': 200, 'body': 'other tenant'}))
        record = RuntimeLog.objects.filter(tenant_id=self.tenant.pk, metadata__attempt_id=attempt).get()
        detail = self.client.get('/api/ops/logs/%s/' % record.pk).data['data']
        self.assertEqual(detail['exchange']['request']['body'], 'correct request')
        self.assertNotIn('other retry', json.dumps(detail, default=str))
        self.assertNotIn('other tenant', json.dumps(detail, default=str))
