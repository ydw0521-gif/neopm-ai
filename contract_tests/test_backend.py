import json
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Tenant, User
from ai import services as analysis
from ai.contracts.schema import EXTRACT_LABELS, FIELDS
from ai.errors import AIError
from ai.models import AnalysisTask, ModelConfiguration
from ai.scenarios import SCENARIOS, validate_output
from ai.security import decrypt, encrypt
from contract_tests.host.models import Contract, Master, Schema, Term

TEXT = ('合同编号：NC-2026-001\n合同名称：南城道路施工合同\n工程项目：南城道路工程\n'
        '合同总额109万元，含税，税率9%。\n签署日期2026年10月16日。\n'
        '合同签订后5个工作日内支付合同总额30%。\n甲方：南城建设有限公司\n乙方：远航施工有限公司')
SOURCES = [{'id': 'text:1', 'text': TEXT}]


def evidence(raw, quote=None):
    return {'raw': raw, 'quote': quote or raw, 'source_id': 'text:1', 'alternatives': []}


def output(**changes):
    fields = {key: None for key in EXTRACT_LABELS}
    fields.update(name=evidence('南城道路施工合同'), project_name=evidence('南城道路工程'),
                  contract_number=evidence('NC-2026-001'), amount=evidence('109万元'),
                  tax_rate=evidence('9%'), amount_basis=evidence('含税'),
                  signed_date=evidence('2026年10月16日'), party_a=evidence('南城建设有限公司'),
                  party_b=evidence('远航施工有限公司'))
    fields.update(changes)
    return {'fields': fields, 'terms': [{'condition': evidence('合同签订后5个工作日内支付合同总额30%。'),
                                       'ratio': evidence('30%')}],
            'tax_rates': [evidence('9%')], 'warnings': []}


def checked(value=None, sources=SOURCES):
    return validate_output('contract_autofill', json.dumps(value or output(), ensure_ascii=False), sources)


class ExtractionTests(SimpleTestCase):
    def test_full_field_catalog_keeps_legacy_nine_fields_unchanged(self):
        self.assertEqual(len(SCENARIOS['contract_extract']['schema']['fields']), 9)
        self.assertEqual(SCENARIOS['contract_extract']['version'], 3)
        self.assertTrue(set(('contract_number', 'project_id', 'company_fi_id', 'vendor_bank_account',
                             'total_amount_tax', 'breach_clause')).issubset(FIELDS))
        self.assertGreaterEqual(len(FIELDS), 29)

    def test_exact_evidence_is_safe_but_paraphrase_kept_for_review(self):
        result = checked(output(name=evidence('南城道路施工合同（修订）', '南城道路施工合同')))
        self.assertFalse(result['fields']['name']['safe_to_prefill'])
        self.assertEqual(result['fields']['name']['raw'], '南城道路施工合同（修订）')
        self.assertTrue(result['fields']['amount']['safe_to_prefill'])

    def test_missing_forged_and_conflicting_sources_never_autofill(self):
        for change in ({'source_id': 'not-authorized'}, {'quote': '伪造原文'},
                       {'alternatives': [evidence('109万元')]}):
            value = evidence('109万元') | change
            self.assertFalse(checked(output(amount=value))['fields']['amount']['safe_to_prefill'])

    def test_absent_fields_are_null_not_model_invented_defaults(self):
        result = checked({'fields': {}})
        self.assertTrue(all(value is None for value in result['fields'].values()))
        self.assertEqual(result['terms'], [])

    def test_model_cannot_return_internal_ids_or_status(self):
        result = checked(output(project_id=evidence('999'), status=evidence('3')))
        self.assertNotIn('project_id', result['fields'])
        self.assertNotIn('status', result['fields'])

    def test_relative_dates_stay_in_condition_and_percent_requires_unit(self):
        value = output(tax_rate=evidence('9'))
        result = checked(value)
        self.assertFalse(result['fields']['tax_rate']['safe_to_prefill'])
        self.assertIsNone(result['terms'][0]['start_date'])
        self.assertTrue(result['terms'][0]['condition']['safe_to_prefill'])

    def test_invalid_whole_output_and_oversize_term_list_are_rejected(self):
        for content in ('[]', '{}', 'invalid'):
            with self.assertRaises(AIError):
                validate_output('contract_autofill', content, SOURCES)
        value = output()
        value['terms'] *= 51
        with self.assertRaises(AIError):
            checked(value)



class BackendTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name='contract-A')
        self.other_tenant = Tenant.objects.create(name='contract-B')
        self.user = User.objects.create_user(username='contract-a', tenant=self.tenant)
        self.other = User.objects.create_user(username='contract-b', tenant=self.other_tenant)
        self.colleague = User.objects.create_user(username='contract-colleague', tenant=self.tenant)
        self.client = self.client_for(self.user)
        self.config = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='fixture',
            base_url='https://models.example.com', model='fixture', encrypted_api_key=encrypt('fixture-only'))
        self.task = AnalysisTask.objects.create(tenant_id=self.tenant.pk, owner_id=self.user.pk,
            scenario='contract_autofill', scenario_version=1, configuration=self.config,
            status='succeeded', input_hash='fixture', idempotency_key='fixture',
            encrypted_input=encrypt(json.dumps({'sources': SOURCES})),
            result=checked(), sources=[{'id': 'text:1', 'name': 'fixture'}])
    def client_for(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(user)))
        return client

    def master(self, field, name, **attrs):
        return Master.objects.create(tenant_id=self.tenant.pk, owner_id=self.user.pk, field=field, name=name, **attrs)
