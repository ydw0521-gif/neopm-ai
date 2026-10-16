"""验证思考预算耗尽、JSON 配置及失败用量，禁止用思考正文冒充结果。"""
import json
from types import SimpleNamespace
from unittest.mock import patch
from django.test import SimpleTestCase, TestCase
from ai import provider, services
from ai.errors import AIError
from ai.models import CallAttempt, ModelConfiguration
from ai.serializers import ConfigurationSerializer
from ai.security import encrypt
from ai.scenarios import CONTRACT_FIELDS, validate_output
from ai.tests.host.models import Tenant, User


class ResponseTests(SimpleTestCase):
    def test_default_payload_does_not_send_optional_vendor_parameters(self):
        config = SimpleNamespace(model='generic', max_output_tokens=2048)
        payload = provider.request_payload(config, [])
        self.assertNotIn('thinking', payload)
        self.assertNotIn('response_format', payload)

    def test_explicit_options_are_sent_with_configured_budget(self):
        config = SimpleNamespace(model='test', max_output_tokens=4096, thinking_mode='disabled', json_mode=True)
        payload = provider.request_payload(config, [])
        self.assertEqual(payload['thinking'], {'type': 'disabled'})
        self.assertEqual(payload['response_format'], {'type': 'json_object'})
        self.assertEqual(payload['max_tokens'], 4096)

    def test_length_finish_preserves_usage_and_does_not_return_reasoning(self):
        body = {'choices': [{'finish_reason': 'length', 'message': {'content': '', 'reasoning_content': 'private-thinking-do-not-store'}}],
                'usage': {'prompt_tokens': 100, 'completion_tokens': 4096}}
        with self.assertRaises(AIError) as error:
            provider.response_content(body)
        self.assertEqual(error.exception.code, 'output_truncated')
        self.assertFalse(error.exception.retryable)
        self.assertEqual(error.exception.usage, {'input_tokens': 100, 'output_tokens': 4096})
        self.assertNotIn('private-thinking', str(error.exception))

    def test_empty_and_reasoning_only_are_distinct(self):
        for message, code in [({'content': ''}, 'empty_response'),
                              ({'content': '', 'reasoning_content': 'private'}, 'reasoning_only')]:
            with self.assertRaises(AIError) as error:
                provider.response_content({'choices': [{'finish_reason': 'stop', 'message': message}]})
            self.assertEqual(error.exception.code, code)

    def test_bad_structure_and_unsafe_usage_are_rejected(self):
        for body in ([], {'choices': []}, {'choices': [{'message': None}]}):
            with self.assertRaises(AIError) as error:
                provider.response_content(body)
            self.assertEqual(error.exception.code, 'invalid_response')
        content, usage = provider.response_content({'choices': [{'message': {'content': '{}'}, 'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': True, 'completion_tokens': -1}})
        self.assertEqual(content, '{}')
        self.assertEqual(usage, {'input_tokens': None, 'output_tokens': None})

    def test_tool_and_filtered_outputs_are_not_accepted(self):
        for reason in ('tool_calls', 'function_call', 'content_filter'):
            with self.assertRaises(AIError):
                provider.response_content({'choices': [{'message': {'content': '{}'}, 'finish_reason': reason}]})

    def test_unknown_thinking_mode_cannot_be_saved(self):
        serializer = ConfigurationSerializer(data={'name': 'test', 'base_url': 'https://models.example.com/v1',
                                                   'model': 'test', 'thinking_mode': 'arbitrary'})
        self.assertFalse(serializer.is_valid())
        self.assertIn('thinking_mode', serializer.errors)

    def test_nonliteral_contract_values_are_retained_with_review_reason(self):
        quote = '自2026年11月1日起至2027年10月31日止'
        fields = {field: None for field in CONTRACT_FIELDS}
        fields['performance_period'] = {'raw': '2026-11-01 至 2027-10-31', 'quote': quote,
                                        'source_id': 'text:1', 'alternatives': []}
        result = validate_output('contract_extract', json.dumps({'fields': fields, 'warnings': []}),
                                 [{'id': 'text:1', 'text': quote}])
        value = result['fields']['performance_period']
        self.assertEqual(value['raw'], '2026-11-01 至 2027-10-31')
        self.assertTrue(value['needs_review'])
        self.assertTrue(value['review_reasons'])
        self.assertFalse(value['evidence_verified'])

    def test_long_contract_clause_preserves_paragraphs_and_exact_evidence(self):
        text = '1. 首付款30%。\n2. 阶段付款40%。\n3. 尾款30%。'
        fields = {field: None for field in CONTRACT_FIELDS}
        fields['payment_terms'] = {'raw': text, 'quote': text, 'source_id': 'text:1', 'alternatives': []}
        result = validate_output('contract_extract', json.dumps({'fields': fields, 'warnings': []}),
                                 [{'id': 'text:1', 'text': text}])
        self.assertEqual(result['fields']['payment_terms']['raw'], text)
        self.assertTrue(result['fields']['payment_terms']['evidence_verified'])


class FailureUsageTests(TestCase):
    def setUp(self):
        """最小真实模型夹具，不重复执行原回归用例。"""
        self.tenant = Tenant.objects.create(name='response-test')
        self.user = User.objects.create_user(username='response-test', tenant_id=self.tenant)
        self.configuration = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='test',
            base_url='https://models.example.com/v1', model='test', encrypted_api_key=encrypt('test-key'))

    def make_task(self):
        return services.create_task(self.user, self.tenant.pk, {'scenario': 'project_summary',
            'configuration_id': self.configuration.pk, 'text': '测试资料', 'idempotency_key': 'response-test'})[0]

    def test_truncated_call_keeps_usage_in_attempt(self):
        task = self.make_task()
        error = AIError('output_truncated', '模型达到输出上限。', 502,
                        usage={'input_tokens': 100, 'output_tokens': 4096})
        with patch('ai.services.provider.complete', side_effect=error):
            services.run_task(str(task.pk))
        task.refresh_from_db()
        attempt = CallAttempt.objects.get(task=task)
        self.assertEqual(task.status, 'failed')
        self.assertEqual(task.error_code, 'output_truncated')
        self.assertEqual((attempt.input_tokens, attempt.output_tokens), (100, 4096))

    def test_connection_test_respects_selected_output_options_and_budget(self):
        self.configuration.max_output_tokens = 4096
        self.configuration.thinking_mode = 'disabled'
        self.configuration.json_mode = True
        self.configuration.save()
        with patch('ai.services.provider.complete', return_value=('{}', {'input_tokens': 10, 'output_tokens': 5})) as complete:
            services.invoke(self.configuration.pk, self.tenant.pk, self.user.pk, [], purpose='connection_test')
        sent = complete.call_args.args[0]
        self.assertEqual(sent.max_output_tokens, 4096)
        self.assertEqual(sent.thinking_mode, 'disabled')
        self.assertTrue(sent.json_mode)
