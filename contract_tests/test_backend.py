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
from ai.contracts import services
from ai.contracts.prefill import decimal_value, normalize_terms, validate_edits
from ai.contracts.schema import EXTRACT_LABELS, FIELDS
from ai.errors import AIError
from ai.models import AnalysisTask, ContractDraft, ModelConfiguration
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

    def test_amount_units_accounts_and_dates_are_typed_without_guessing(self):
        self.assertEqual(validate_edits({'amount': '1.09亿元', 'vendor_bank_account': '0012 0034-0056',
                                         'signed_date': '2026年10月16日'}),
                         {'amount': '109000000.00', 'vendor_bank_account': '001200340056', 'signed_date': '2026-10-16'})
        for value in ('NaN', '-1', '10.001元', 1.2, True, '100%', '1e9'):
            with self.assertRaises(AIError):
                validate_edits({'amount': value})
        for value in ('下周五', '2026-02-30'):
            with self.assertRaises(AIError):
                validate_edits({'signed_date': value})
        with self.assertRaises(AIError):
            validate_edits({'status': '3'})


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
        self.project = self.master('project_id', '南城道路工程')
        self.client_master = self.master('client_id', '南城建设有限公司')
        self.vendor = self.master('vendor_id', '远航施工有限公司')
        self.rate = self.master('tax_rate_id', '9%', percentage='9')
        self.schema = Schema.objects.create(tenant_id=self.tenant.pk, owner_id=self.user.pk, config={
            'connected': True, 'schema_version': 'v1', 'fields': {key: {'required': True} for key in
                ('name', 'project_id', 'amount', 'client_id', 'vendor_id')},
            'defaults': {'contract_nature': '1'}, 'initial_contract': True, 'terms_required': True})
        self.task = AnalysisTask.objects.create(tenant_id=self.tenant.pk, owner_id=self.user.pk,
            scenario='contract_autofill', scenario_version=1, configuration=self.config,
            status='succeeded', input_hash='fixture', idempotency_key='fixture',
            encrypted_input=encrypt(json.dumps({'sources': SOURCES})),
            result=checked(), sources=[{'id': 'text:1', 'name': 'fixture'}])
        self.url = '/api/ai/contracts/drafts/'

    def client_for(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(user)))
        return client

    def master(self, field, name, **attrs):
        return Master.objects.create(tenant_id=self.tenant.pk, owner_id=self.user.pk, field=field, name=name, **attrs)

    def create(self, **attrs):
        response = self.client.post(self.url, {'task_id': str(self.task.pk), **attrs}, format='json')
        self.assertIn(response.status_code, (200, 201), response.data)
        return response.data['data']

    def detail_url(self, draft):
        return self.url + draft['id'] + '/'

    def read(self, draft):
        response = self.client.get(self.detail_url(draft))
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']

    def edit(self, draft, **values):
        response = self.client.patch(self.detail_url(draft), {'revision': draft['revision'], 'values': values}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['data']

    def confirm(self, draft, **attrs):
        return self.client.post(self.detail_url(draft) + 'confirm/', {
            'revision': draft['revision'], 'preview_hash': draft['preview_hash'], 'confirm': True, **attrs}, format='json')

    def config_update(self, **attrs):
        self.schema.config.update(attrs)
        self.schema.save()

    def test_full_prefill_uses_master_ids_and_decimal_rules_without_business_writes(self):
        result = self.create()
        values = result['values']
        self.assertEqual(values['project_id'], self.project.pk)
        self.assertEqual(values['client_id'], self.client_master.pk)
        self.assertEqual(values['amount'], '1090000.00')
        self.assertEqual(values['excluding_tax_amount'], '1000000.00')
        self.assertEqual(values['tax_amount'], '90000.00')
        self.assertEqual(values['total_amount'], '1090000.00')
        self.assertEqual(values['signed_date'], '2026-10-16')
        self.assertIsNone(values['application_date'])
        self.assertIsNone(values['company_id'])
        self.assertTrue(result['can_save'])
        self.assertFalse(Contract.objects.exists())
        self.assertEqual(result['terms'][0]['ratio'], '30')
        self.assertIsNone(result['terms'][0]['amount'])

    def test_draft_data_encrypted_and_not_in_database_plaintext(self):
        result = self.create()
        draft = ContractDraft.objects.get(pk=result['id'])
        self.assertNotIn('南城', draft.encrypted_document)
        self.assertIn('南城', decrypt(draft.encrypted_document))

    def test_repeat_creation_is_idempotent_and_different_target_rejected(self):
        first = self.create()
        self.assertEqual(self.create()['id'], first['id'])
        response = self.client.post(self.url, {'task_id': str(self.task.pk), 'project_id': self.project.pk}, format='json')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(ContractDraft.objects.count(), 1)

    def test_unauthorized_and_same_tenant_other_owner_cannot_access_draft(self):
        draft = self.create()
        for user in (self.other, self.colleague):
            client = self.client_for(user)
            self.assertEqual(client.get(self.detail_url(draft)).status_code, 404)
            self.assertEqual(client.patch(self.detail_url(draft), {'revision': 1, 'values': {'name': '改名'}}, format='json').status_code, 404)
            self.assertEqual(client.post(self.detail_url(draft) + 'confirm/', {'revision': 1,
                'preview_hash': draft['preview_hash'], 'confirm': True}, format='json').status_code, 404)
        self.assertEqual(self.client.get(self.detail_url(draft), HTTP_TENANT_ID=str(self.other_tenant.pk)).status_code, 403)
        self.assertEqual(APIClient().get(self.detail_url(draft)).status_code, 401)

    def test_target_project_and_source_permissions_are_rechecked(self):
        self.assertEqual(self.client.post(self.url, {'task_id': str(self.task.pk), 'target': 'arbitrary'}, format='json').status_code, 403)
        draft = self.create(project_id=self.project.pk)
        self.project.is_active = False
        self.project.save()
        self.assertEqual(self.client.get(self.detail_url(draft)).status_code, 403)
        with patch('ai.services.check_sources', side_effect=AIError('source_denied', '无权访问资料。', 403)):
            self.assertEqual(self.client.get(self.detail_url(draft)).status_code, 403)

    def test_ambiguous_and_similar_names_not_silently_chosen(self):
        self.master('client_id', '南城建设有限公司')
        result = self.create()
        self.assertIsNone(result['values']['client_id'])
        self.assertEqual(result['fields']['client_id']['status'], 'ambiguous')
        self.assertFalse(result['can_save'])
        self.assertEqual(len(result['fields']['client_id']['candidates']), 2)
        result = self.edit(result, client_id=self.client_master.pk)
        self.assertEqual(result['values']['client_id'], self.client_master.pk)

    def test_missing_master_and_foreign_ids_are_not_accepted(self):
        self.client_master.name = '南城建设集团'
        self.client_master.save()
        result = self.create()
        self.assertIsNone(result['values']['client_id'])
        other = Master.objects.create(tenant_id=self.other_tenant.pk, owner_id=self.other.pk,
                                     field='client_id', name='南城建设有限公司')
        result = self.edit(result, client_id=other.pk)
        self.assertIsNone(result['values']['client_id'])
        self.assertFalse(result['can_save'])
        self.assertNotIn(other.pk, [row['id'] for row in result['fields']['client_id']['candidates']])

    def test_user_edits_survive_reads_and_can_be_cleared_or_reset(self):
        result = self.edit(self.create(), name='用户修改后的合同', client_id=None)
        self.assertEqual(self.read(result)['values']['name'], '用户修改后的合同')
        self.assertIsNone(result['values']['client_id'])
        response = self.client.patch(self.detail_url(result), {'revision': result['revision'],
                                    'reset_fields': ['client_id']}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['values']['client_id'], self.client_master.pk)

    def test_optimistic_revision_and_preview_hash_prevent_stale_confirmation(self):
        before = self.create()
        after = self.edit(before, name='用户修改后的合同')
        self.assertEqual(self.client.patch(self.detail_url(before), {'revision': before['revision'],
            'values': {'name': '旧页面覆盖'}}, format='json').status_code, 409)
        self.assertEqual(self.confirm(before).status_code, 409)
        self.config_update(schema_version='v2')
        self.assertEqual(self.confirm(after).status_code, 409)
        current = self.read(after)
        self.assertEqual(self.confirm(current).status_code, 200)

    def test_only_explicit_confirmation_saves_main_and_terms_once(self):
        draft = self.create()
        self.assertEqual(self.confirm(draft, confirm=False).status_code, 400)
        result = self.confirm(draft)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertTrue(result.data['data']['business_saved'])
        self.assertEqual(result.data['data']['status'], 'saved')
        self.assertEqual(Contract.objects.count(), 1)
        self.assertEqual(Term.objects.count(), 1)
        self.assertEqual(self.confirm(draft).status_code, 200)
        self.assertEqual(Contract.objects.count(), 1)
        self.assertNotIn('private_extra', result.data['data']['business_record'])
        self.assertEqual(self.client.delete(self.detail_url(draft)).status_code, 409)
        self.assertEqual(self.client.patch(self.detail_url(draft), {'revision': 1, 'values': {}}, format='json').status_code, 409)

    def test_remote_commit_then_timeout_retries_same_key_without_duplicate(self):
        self.config_update(timeout_after_commit=True)
        draft = self.create()
        response = self.confirm(draft)
        self.assertEqual(response.status_code, 503, response.data)
        self.assertNotIn('test-private', json.dumps(response.data))
        self.assertEqual(Contract.objects.count(), 1)
        current = self.read(draft)
        self.assertEqual(current['status'], 'submitting')
        self.assertEqual(self.client.delete(self.detail_url(current)).status_code, 409)
        self.assertEqual(self.confirm(current).status_code, 200)
        self.assertEqual(Contract.objects.count(), 1)
        self.assertEqual(Term.objects.count(), 1)

    def test_business_transaction_rolls_back_main_and_children_on_failure(self):
        self.config_update(fail_after_terms=True)
        draft = self.create()
        self.assertEqual(self.confirm(draft).status_code, 503)
        self.assertEqual(Contract.objects.count(), 0)
        self.assertEqual(Term.objects.count(), 0)
        self.config_update(fail_after_terms=False)
        self.assertEqual(self.confirm(self.read(draft)).status_code, 200)
        self.assertEqual(Contract.objects.count(), 1)

    def test_business_risk_and_revoked_master_access_block_save(self):
        draft = self.create()
        self.config_update(risk_blocked=True)
        current = self.read(draft)
        self.assertFalse(current['can_save'])
        self.assertEqual(self.confirm(current).status_code, 409)
        self.config_update(risk_blocked=False)
        self.vendor.is_active = False
        self.vendor.save()
        current = self.read(draft)
        self.assertIsNone(current['values']['vendor_id'])
        self.assertEqual(self.confirm(current).status_code, 409)
        self.assertFalse(Contract.objects.exists())

    def test_read_only_defaults_cannot_be_edited(self):
        self.config_update(fields=self.schema.config['fields'] | {'name': {'writable': False}},
                           defaults={'name': '系统名称', 'contract_nature': '1'})
        draft = self.create()
        self.assertEqual(draft['values']['name'], '系统名称')
        response = self.client.patch(self.detail_url(draft), {'revision': 1, 'values': {'name': '绕过只读'}}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_amount_conflict_and_supplement_without_parent_block_save(self):
        draft = self.edit(self.create(), tax_amount='80000', contract_nature='2')
        codes = {item['code'] for item in draft['issues']}
        self.assertIn('amount_rate_conflict', codes)
        self.assertIn('parent_required', codes)
        self.assertFalse(draft['can_save'])
        self.assertEqual(self.confirm(draft).status_code, 409)

    def test_mixed_rates_do_not_compute_single_rate_tax(self):
        value = output()
        value['tax_rates'].append(evidence('6%', '6%'))
        self.task.result = checked(value, [{'id': 'text:1', 'text': TEXT + '\n服务部分税率6%'}])
        self.task.save()
        draft = self.create()
        self.assertIsNone(draft['values']['excluding_tax_amount'])
        self.assertIsNone(draft['values']['tax_amount'])
        self.assertIn('mixed_tax_rates', [item['code'] for item in draft['issues']])
        self.assertFalse(draft['can_save'])

    def test_tax_rounding_is_half_up_and_explicit_clear_is_preserved(self):
        draft = self.edit(self.create(), amount='100', tax_rate_percent='9', tax_rate_id=None)
        self.assertEqual(draft['values']['excluding_tax_amount'], '91.74')
        self.assertEqual(draft['values']['tax_amount'], '8.26')
        draft = self.edit(draft, excluding_tax_amount=None)
        self.assertIsNone(draft['values']['excluding_tax_amount'])

    def test_without_gross_basis_or_initial_context_do_not_guess_amounts(self):
        self.config_update(initial_contract=False)
        self.task.result = checked(output(amount_basis=None))
        self.task.save()
        draft = self.create()
        self.assertIsNone(draft['values']['including_tax_amount'])
        self.assertIsNone(draft['values']['total_amount'])

    def test_user_can_edit_all_terms_without_field_checkboxes(self):
        draft = self.create()
        response = self.client.patch(self.detail_url(draft), {'revision': 1, 'terms': [
            {'name': '预付款', 'condition': '签约并收到履约保函后支付', 'ratio': '30%', 'amount': '32.7万元'}]}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        current = response.data['data']
        self.assertEqual(current['terms'][0]['amount'], '327000.00')
        self.assertEqual(self.confirm(current).status_code, 200)
        self.assertEqual(Term.objects.get().payload['condition'], '签约并收到履约保函后支付')

    def test_invalid_term_dates_or_unknown_fields_are_not_persisted(self):
        draft = self.create()
        for payload in ({'terms': [{'condition': 'test', 'start_date': '下周'}]},
                        {'terms': [{'condition': 'test', 'status': 'approved'}]},
                        {'values': {'number': 'forged'}}, {'tenant_id': self.other_tenant.pk},
                        {'values': {'amount': True}}):
            response = self.client.patch(self.detail_url(draft), {'revision': 1, **payload}, format='json')
            self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(self.read(draft)['revision'], 1)

    def test_unconnected_mode_still_previews_but_never_pretends_business_saved(self):
        with override_settings(AI_CONTRACT_BACKEND='ai.contracts.business.UnconnectedBackend'):
            draft = self.create()
            self.assertFalse(draft['business_connected'])
            self.assertFalse(draft['can_save'])
            self.assertEqual(draft['values']['name'], '南城道路施工合同')
            self.assertIsNone(draft['values']['client_id'])
            self.assertEqual(self.confirm(draft).status_code, 503)
        self.assertFalse(Contract.objects.exists())
        self.assertEqual(ContractDraft.objects.get().status, 'draft')

    def test_source_task_deletion_protected_until_draft_deleted(self):
        draft = self.create()
        task_url = '/api/ai/tasks/' + str(self.task.pk) + '/'
        self.assertEqual(self.client.delete(task_url).status_code, 409)
        self.assertEqual(self.client.delete(self.detail_url(draft)).status_code, 200)
        self.assertEqual(self.client.delete(task_url).status_code, 200)

    def test_legacy_task_and_unfinished_task_cannot_create_drafts(self):
        for key, value in (('scenario', 'contract_extract'), ('status', 'pending')):
            original = getattr(self.task, key)
            setattr(self.task, key, value)
            self.task.save()
            response = self.client.post(self.url, {'task_id': str(self.task.pk)}, format='json')
            self.assertEqual(response.status_code, 409)
            setattr(self.task, key, original)
        self.assertFalse(ContractDraft.objects.exists())

    def test_new_scenario_runs_through_existing_task_pipeline_with_mock_model(self):
        task, _ = analysis.create_task(self.user, self.tenant.pk, {'scenario': 'contract_autofill',
            'configuration_id': self.config.pk, 'idempotency_key': str(uuid.uuid4()), 'text': TEXT})
        with patch('ai.services.provider.complete', return_value=(json.dumps(output()), {'input_tokens': 30, 'output_tokens': 50})):
            analysis.run_task(task.pk)
        task.refresh_from_db()
        self.assertEqual(task.status, 'succeeded', task.error_message)
        self.assertTrue(task.result['fields']['name']['safe_to_prefill'])

    def test_headless_scenario_is_opt_in_so_existing_frontend_does_not_misrender_it(self):
        visible = self.client.get('/api/ai/scenarios/').data['data']
        self.assertNotIn('contract_autofill', [item['code'] for item in visible])
        visible = self.client.get('/api/ai/scenarios/?include_backend_only=true').data['data']
        self.assertIn('contract_autofill', [item['code'] for item in visible])
        response = self.client.get('/api/ai/contracts/fields/')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['data']['ocr_supported'])

    def test_http_diagnostics_omit_sensitive_contract_draft_bodies(self):
        from types import SimpleNamespace
        from ops.exchanges import http_exchange
        from rest_framework.response import Response
        request = SimpleNamespace(path_info='/api/ai/contracts/drafts/', method='POST', headers={}, GET={},
            ops_tenant_id=self.tenant.pk, ops_body={'values': {'vendor_bank_account': 'bank-private-test'}})
        response = Response({'data': {'values': {'vendor_bank_account': 'bank-private-test'}, 'terms': ['private-terms']}})
        result = json.dumps(http_exchange(request, response))
        self.assertNotIn('bank-private-test', result)
        self.assertNotIn('private-terms', result)

    def test_cleanup_removes_expired_unsubmitted_draft_and_source_task(self):
        draft = self.create()
        stale = timezone.now() - timedelta(days=100)
        ContractDraft.objects.filter(pk=draft['id']).update(updated_at=stale)
        AnalysisTask.objects.filter(pk=self.task.pk).update(finished_at=stale)
        self.assertEqual(analysis.cleanup(), 1)
        self.assertFalse(ContractDraft.objects.exists())

    def test_cleanup_preserves_saved_idempotency_link_without_contract_content(self):
        draft = self.create()
        self.assertEqual(self.confirm(draft).status_code, 200)
        stale = timezone.now() - timedelta(days=100)
        ContractDraft.objects.filter(pk=draft['id']).update(updated_at=stale)
        AnalysisTask.objects.filter(pk=self.task.pk).update(finished_at=stale)
        self.assertEqual(analysis.cleanup(), 0)
        self.assertEqual(ContractDraft.objects.get().encrypted_document, '')
        self.task.refresh_from_db()
        self.assertIsNone(self.task.result)
        current = self.read(draft)
        self.assertTrue(current['content_expired'])
        self.assertTrue(current['business_saved'])
        self.assertEqual(self.confirm(draft).status_code, 200)
        self.assertEqual(Contract.objects.count(), 1)

    def test_cleanup_keeps_unconfirmed_remote_submission_for_reconciliation(self):
        self.config_update(timeout_after_commit=True)
        draft = self.create()
        self.assertEqual(self.confirm(draft).status_code, 503)
        stale = timezone.now() - timedelta(days=100)
        ContractDraft.objects.filter(pk=draft['id']).update(updated_at=stale)
        AnalysisTask.objects.filter(pk=self.task.pk).update(finished_at=stale)
        self.assertEqual(analysis.cleanup(), 0)
        self.assertTrue(ContractDraft.objects.get().encrypted_document)
        self.assertEqual(self.confirm(self.read(draft)).status_code, 200)
        self.assertEqual(Contract.objects.count(), 1)

    def test_ambiguous_tax_evidence_requires_correction_not_whole_task_failure(self):
        value = output(tax_rate=evidence('9%', '伪造引用'))
        self.task.result = checked(value)
        self.task.save()
        draft = self.create()
        self.assertIsNone(draft['values']['tax_amount'])
        self.assertFalse(draft['can_save'])
        draft = self.edit(draft, tax_rate_percent='9')
        self.assertEqual(draft['values']['tax_amount'], '90000.00')
        self.assertTrue(draft['can_save'])

    def test_tax_choice_must_agree_with_percentage(self):
        draft = self.edit(self.create(), tax_rate_percent='6')
        self.assertIn('tax_rate_conflict', [item['code'] for item in draft['issues']])
        self.assertFalse(draft['can_save'])

    def test_oversize_candidates_never_auto_pick_a_truncated_unique_match(self):
        for i in range(21):
            self.master('client_id', '其他单位' + str(i))
        draft = self.create()
        self.assertIsNone(draft['values']['client_id'])
        self.assertFalse(draft['can_save'])

    def test_optional_reference_entered_by_user_is_not_silently_discarded(self):
        draft = self.edit(self.create(), department_id=999999)
        self.assertIsNone(draft['values']['department_id'])
        self.assertFalse(draft['can_save'])
        self.assertEqual(self.confirm(draft).status_code, 409)

    def test_saved_snapshot_does_not_change_when_business_defaults_change(self):
        draft = self.create()
        self.assertEqual(self.confirm(draft).status_code, 200)
        self.config_update(defaults={'name': '后来的默认名称'}, fields={'name': {'writable': False}})
        current = self.read(draft)
        self.assertEqual(current['values']['name'], '南城道路施工合同')
        self.assertTrue(current['business_saved'])

    def test_readonly_field_without_context_default_is_not_filled_from_ai(self):
        self.config_update(fields=self.schema.config['fields'] | {'contract_number': {'writable': False}})
        draft = self.create()
        self.assertIsNone(draft['values']['contract_number'])

    def test_malformed_body_returns_400_and_does_not_create_draft(self):
        for value in ([], [{'task_id': str(self.task.pk)}], 'not-an-object'):
            response = self.client.post(self.url, value, format='json')
            self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(ContractDraft.objects.exists())

    def test_archived_saved_record_still_checks_original_project_access(self):
        draft = self.create()
        self.assertEqual(self.confirm(draft).status_code, 200)
        ContractDraft.objects.filter(pk=draft['id']).update(encrypted_document='')
        self.project.is_active = False
        self.project.save()
        self.assertEqual(self.client.get(self.detail_url(draft)).status_code, 403)

    def test_malformed_business_schema_cannot_enable_save_by_truthy_string(self):
        draft = self.create()
        self.config_update(connected='false')
        self.assertEqual(self.client.get(self.detail_url(draft)).status_code, 503)
        self.assertEqual(self.confirm(draft).status_code, 503)
        self.assertFalse(Contract.objects.exists())
