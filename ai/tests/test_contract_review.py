"""合同字段差异可供人工确认，真正失败时返回客户可读说明。"""
import json
from types import SimpleNamespace
from unittest.mock import patch
from django.test import SimpleTestCase, TestCase
from ai.errors import AIError
from ai.models import AnalysisTask, ModelConfiguration
from ai.presentation import failure_info
from ai.scenarios import validate_output
from ai.security import encrypt
from ai.serializers import TaskSerializer
from ai import services
from ai.tests.host.models import Tenant, User

SOURCES = [{'id': 'text:1', 'text': '合同金额100万元。合同签订后5个工作日内支付合同总额的30%。'}]

def check(fields):
    return validate_output('contract_extract', json.dumps({'fields': fields, 'warnings': []}), SOURCES)

class ReviewTests(SimpleTestCase):
    def test_rewritten_payment_does_not_discard_other_fields(self):
        result = check({'payment_terms': {'raw': '签约后5日内付30%', 'quote': '合同签订后5个工作日内支付合同总额的30%。', 'source_id': 'text:1'},
            'amount': {'raw': '100万元', 'quote': '合同金额100万元', 'source_id': 'text:1'}})
        payment = result['fields']['payment_terms']
        self.assertEqual(payment['raw'], '签约后5日内付30%')
        self.assertTrue(payment['needs_review'])
        self.assertTrue(payment['quote_verified'])
        self.assertFalse(payment['evidence_verified'])
        self.assertEqual(result['fields']['amount']['normalized'], '1000000')
        self.assertFalse(result['fields']['amount']['needs_review'])

    def test_quote_that_does_not_match_source_is_a_review_item(self):
        field = check({'name': {'raw': '测试合同', 'quote': '虚构引用', 'source_id': 'text:1'}})['fields']['name']
        self.assertFalse(field['quote_verified'])
        self.assertTrue(field['needs_review'])
        self.assertIn('引用片段', field['review_reasons'][0])

    def test_missing_quote_and_unknown_source_preserve_value_with_clear_reason(self):
        value = check({'name': {'raw': '测试合同', 'source_id': 'not-provided'}})['fields']['name']
        self.assertEqual(value['raw'], '测试合同')
        self.assertIsNone(value['source_id'])
        self.assertEqual(len(value['review_reasons']), 2)

    def test_malformed_field_does_not_erase_usable_field(self):
        result = check({'payment_terms': [1, 2], 'amount': {'raw': '100万元', 'quote': '合同金额100万元', 'source_id': 'text:1'}})
        self.assertIsNone(result['fields']['payment_terms'])
        self.assertEqual(result['fields']['amount']['raw'], '100万元')
        self.assertIn('付款约定', result['warnings'][0])

    def test_partial_fields_are_allowed_unknown_fields_ignored(self):
        result = check({'unknown_internal': 'x', 'name': None})
        self.assertEqual(len(result['fields']), 9)
        self.assertNotIn('unknown_internal', result['fields'])

    def test_bad_alternatives_and_nonliteral_candidates_are_reviewable(self):
        value = check({'amount': {'raw': '100万元', 'quote': '合同金额100万元', 'source_id': 'text:1', 'alternatives': [None, {'raw': '其他金额'}]}})['fields']['amount']
        self.assertEqual(len(value['alternatives']), 1)
        self.assertTrue(value['needs_review'])
        malformed = check({'name': {'raw': '测试', 'alternatives': 'not-list'}})['fields']['name']
        self.assertTrue(malformed['needs_review'])

    def test_empty_value_is_unrecognized_not_a_selected_fact(self):
        self.assertIsNone(check({'name': {'raw': ' '}})['fields']['name'])

    def test_warning_labels_are_translated_without_rewriting_extracted_content(self):
        output = {'fields': {'name': {'raw': 'payment_terms', 'quote': 'payment_terms', 'source_id': 'text:1'}}, 'warnings': ['请确认 payment_terms 和 performance_period']}
        result = validate_output('contract_extract', json.dumps(output), SOURCES)
        self.assertEqual(result['warnings'], ['请确认 付款约定 和 履行期限'])
        self.assertEqual(result['fields']['name']['raw'], 'payment_terms')

    def test_long_field_is_bounded_and_requires_review(self):
        value = check({'name': {'raw': '长' * 9000, 'quote': '长' * 9000, 'source_id': 'text:1'}})['fields']['name']
        self.assertEqual(len(value['raw']), 8000)
        self.assertEqual(len(value['quote']), 8000)
        self.assertTrue(value['needs_review'])

    def test_unreadable_whole_output_still_fails_with_customer_language(self):
        for content in ('not json', '[]', '{"fields":[]}'):
            with self.assertRaises(AIError) as error:
                validate_output('contract_extract', content, SOURCES)
            self.assertEqual(error.exception.code, 'invalid_output')
            self.assertNotIn('payment_terms', error.exception.message)

class FailurePresentationTests(SimpleTestCase):
    def task(self, **values):
        return SimpleNamespace(**({'status': 'failed', 'error_code': 'invalid_output', 'error_message': '', 'encrypted_input': 'retained'} | values))

    def test_legacy_english_field_error_is_presented_in_chinese(self):
        info = failure_info(self.task(error_message='字段 payment_terms：模型提取值未逐字包含于引用原文'))
        self.assertIn('付款约定', info['title'])
        self.assertNotIn('payment_terms', json.dumps(info, ensure_ascii=False))
        self.assertTrue(info['can_retry'])

    def test_unknown_internal_error_never_echoes_secrets(self):
        info = failure_info(self.task(error_code='unexpected-code', error_message='password=internal-secret'))
        self.assertNotIn('internal-secret', json.dumps(info))
        self.assertTrue(info['suggestions'])

    def test_timeout_and_service_configuration_have_actionable_messages(self):
        timeout = failure_info(self.task(error_code='provider_timeout'))
        self.assertIn('时间', timeout['title'])
        self.assertTrue(timeout['can_retry'])
        config = failure_info(self.task(error_code='invalid_api_key'))
        self.assertFalse(config['can_retry'])
        self.assertIn('管理员', config['suggestions'][0])

    def test_expired_input_asks_for_resubmission_and_success_has_no_failure(self):
        info = failure_info(self.task(encrypted_input=''))
        self.assertEqual(info['next_action'], 'create')
        self.assertFalse(info['can_retry'])
        self.assertIsNone(failure_info(self.task(status='succeeded')))

    def test_task_serializer_adds_presentation_without_rewriting_historical_error(self):
        task = AnalysisTask(status='failed', error_code='invalid_output', error_message='字段 payment_terms：历史错误', encrypted_input='retained')
        data = TaskSerializer(task).data
        self.assertEqual(data['error_message'], task.error_message)
        self.assertEqual(data['failure_info']['field_label'], '付款约定')

class TaskReviewTests(TestCase):
    def test_rewritten_contract_result_finishes_successfully(self):
        tenant = Tenant.objects.create(name='review-test')
        user = User.objects.create_user(username='review-test', tenant_id=tenant)
        config = ModelConfiguration.objects.create(tenant_id=tenant.pk, name='test', base_url='https://models.example.com', model='test', encrypted_api_key=encrypt('test-key'))
        task, _ = services.create_task(user, tenant.pk, {'scenario': 'contract_extract', 'configuration_id': config.pk, 'idempotency_key': 'review', 'text': SOURCES[0]['text']})
        output = json.dumps({'fields': {'payment_terms': {'raw': '签约后5日内付30%', 'quote': '合同签订后5个工作日内支付合同总额的30%。', 'source_id': 'text:1'}}})
        with patch('ai.services.provider.complete', return_value=(output, {'input_tokens': 1, 'output_tokens': 1})):
            services.run_task(task.pk)
        task.refresh_from_db()
        self.assertEqual(task.status, 'succeeded')
        self.assertTrue(task.result['fields']['payment_terms']['needs_review'])
        self.assertEqual(task.error_code, '')
