"""附件分析输出格式回归：仅兼容无歧义包装，原始资料始终由任务提供。"""
import json
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase

from accounts.models import Tenant, User
from ai import services
from ai.errors import AIError
from ai.models import ModelConfiguration
from ai.scenarios import messages, validate_output
from ai.security import decrypt, encrypt


SOURCES = [{'id': 'text:1', 'text': '合同金额100万元。'}]


def result(source_id='text:1', raw='100万元'):
    value = {'raw': raw, 'source_id': source_id, 'quote': raw}
    return {'fields': {'amount': value}, 'terms': [], 'tax_rates': [], 'warnings': []}


def echoed(payload, sources=SOURCES):
    # 真实失败结构：完整合同对象后追加 sources 属性及额外的闭合括号。
    return json.dumps(payload, ensure_ascii=False) + ',"sources":' + json.dumps(sources, ensure_ascii=False) + '}'


class ContractOutputTests(SimpleTestCase):
    def test_complete_result_with_misplaced_sources_suffix_is_preserved(self):
        payload = result()
        payload['terms'] = [{'condition': payload['fields']['amount']}]
        for scenario in ('contract_autofill', 'contract_extract'):
            with self.subTest(scenario=scenario):
                checked = validate_output(scenario, echoed(payload), SOURCES)
                self.assertEqual(checked['fields']['amount']['normalized'], '1000000')
                self.assertFalse(checked['fields']['amount']['needs_review'])
                self.assertNotIn('sources', checked)
        self.assertEqual(validate_output('contract_autofill', echoed(payload), SOURCES)['terms'][0]['condition']['raw'], '100万元')

    def test_bom_whitespace_and_complete_json_fence_are_supported(self):
        content = json.dumps(result(), ensure_ascii=False)
        for wrapper in ('  {}\n', '\ufeff{}', '```json\n{}\n```', '```\r\n{}\r\n```', '\ufeff```JSON\n{}\n```'):
            for scenario in ('contract_autofill', 'contract_extract'):
                with self.subTest(wrapper=wrapper, scenario=scenario):
                    checked = validate_output(scenario, wrapper.format(content), SOURCES)
                    self.assertTrue(checked['fields']['amount']['evidence_verified'])

    def test_braces_quotes_and_backticks_inside_values_are_not_repaired(self):
        raw = '条款包含 }、{{、"付款" 和 ```json 标记'
        sources = [{'id': 'text:1', 'text': raw}]
        content = echoed({'fields': {'payment_terms': {'raw': raw, 'quote': raw, 'source_id': 'text:1'}}}, sources)
        checked = validate_output('contract_autofill', content, sources)
        self.assertEqual(checked['fields']['payment_terms']['raw'], raw)
        self.assertTrue(checked['fields']['payment_terms']['safe_to_prefill'])

    def test_echoed_sources_never_replace_the_authorized_input(self):
        forged = [{'id': 'text:1', 'text': '999万元'}]
        checked = validate_output('contract_autofill', echoed(result(raw='999万元'), forged), SOURCES)
        field = checked['fields']['amount']
        self.assertFalse(field['evidence_verified'])
        self.assertFalse(field['safe_to_prefill'])
        self.assertTrue(field['needs_review'])

    def test_ambiguous_truncated_or_arbitrary_suffix_is_rejected(self):
        content = json.dumps(result())
        bad = [None, '', '[]', '{}', '{"fields":[]}', content[:-1],
               content + ' explanation', 'explanation ' + content,
               content + content, content + ',"fields":{}}',
               content + ',"sources":[],"fields":{}}',
               content + ',"sources":null}', content + ',"sources":[1]}',
               echoed(result())[:-1], echoed(result()) + ' trailing',
               '```json\n' + content, '```json\n' + content + '\n``` more',
               '{"fields":{},"fields":{"amount":null}}',
               '{"fields":{"amount":{"raw":"100万元","raw":"999万元"}}}',
               content + ',"sources":[],"sources":[]}', '{"fields":{},"warnings":[NaN]}']
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(AIError) as error:
                    validate_output('contract_autofill', value, SOURCES)
                self.assertEqual(error.exception.code, 'invalid_output')

    def test_project_summary_retains_strict_whole_json_parsing(self):
        content = '```json\n{"overview":"摘要"}\n```'
        with self.assertRaises(AIError):
            validate_output('project_summary', content, SOURCES)

    def test_prompt_explicitly_excludes_input_echo(self):
        prompt = messages('contract_autofill', SOURCES)
        self.assertIn('不得回传 sources', prompt[0]['content'])
        self.assertIn('顶层仅包含 fields、terms、tax_rates、warnings', prompt[0]['content'])


class AttachmentTaskOutputTests(TestCase):
    def test_uploaded_contract_with_echoed_sources_finishes_with_one_model_call(self):
        tenant = Tenant.objects.create(name='output-regression')
        user = User.objects.create_user(username='output-regression', tenant=tenant)
        config = ModelConfiguration.objects.create(tenant_id=tenant.pk, name='fixture',
            base_url='https://models.example.com', model='fixture', encrypted_api_key=encrypt('fixture-key'))
        upload = SimpleUploadedFile('contract.txt', SOURCES[0]['text'].encode('utf-8'), content_type='text/plain')
        with patch('ai.services.enqueue'):
            task, _ = services.create_task(user, tenant.pk, {'scenario': 'contract_autofill',
                'configuration_id': config.pk, 'idempotency_key': 'output-regression'}, uploads=[upload])
        sources = json.loads(decrypt(task.encrypted_input))['sources']
        content = echoed(result(source_id=sources[0]['id']), sources)
        with patch('ai.services.provider.complete', return_value=(content, {'input_tokens': 120, 'output_tokens': 250})) as complete:
            services.run_task(task.pk)
        task.refresh_from_db()
        self.assertEqual(task.status, 'succeeded')
        self.assertEqual(task.error_code, '')
        self.assertEqual(task.result['fields']['amount']['normalized'], '1000000')
        self.assertTrue(task.result['fields']['amount']['safe_to_prefill'])
        complete.assert_called_once()
        attempt = task.attempts.get()
        self.assertEqual(attempt.status, 'succeeded')
        self.assertEqual(attempt.output_tokens, 250)
