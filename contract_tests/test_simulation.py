"""本地模拟使用真实适配器、真实事务和真实主从表，不替换保存结果。"""
import io
import json
import uuid
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Tenant, User
from ai.contracts import business, services
from ai.contracts.simulation import SimulationBackend, receipt, seed
from ai.errors import AIError
from ai.models import AgentConversation, AnalysisTask, ContractDraft, ModelConfiguration, SimulationContract, SimulationReference, SimulationTerm
from ai.scenarios import validate_output
from ai.security import decrypt, encrypt
from ops.models import RuntimeLog
from contract_tests.helpers import indexed_events


@override_settings(AI_CONTRACT_SIMULATION=True, LOCAL_MODE=True)
class ContractSimulationTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name='模拟租户')
        self.other_tenant = Tenant.objects.create(name='另一个模拟租户')
        self.user = User.objects.create_user(username='simulation-user', tenant=self.tenant)
        self.other = User.objects.create_user(username='simulation-other', tenant=self.other_tenant)
        self.colleague = User.objects.create_user(username='simulation-colleague', tenant=self.tenant)
        self.refs = seed(self.user, self.tenant.pk)
        self.config = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='simulation-model',
            base_url='https://models.example.com/v1', model='fixture', encrypted_api_key=encrypt('fixture-only'))
        fields = {'name': '模拟合同', 'project_name': self.refs['project'].name,
            'contract_category_name': self.refs['contract_category'].name, 'contract_nature': '原始合同',
            'object_type': '业主合同', 'receive_or_pay': '收款', 'party_a': self.refs['client'].name,
            'party_b': self.refs['vendor'].name, 'amount': '109万元', 'amount_basis': '含税', 'tax_rate': '9%',
            'contract_number': 'FILE-001', 'currency': '人民币'}
        text = '\n'.join(fields.values()) + '\n签约后支付30%。验收后支付70%。'
        def evidence(value):
            return {'raw': value, 'source_id': 'text:1', 'quote': value, 'alternatives': []}
        output = {'fields': {key: evidence(value) for key, value in fields.items()}, 'terms': [
            {'condition': evidence('签约后支付30%'), 'ratio': evidence('30%')},
            {'condition': evidence('验收后支付70%'), 'ratio': evidence('70%')}], 'tax_rates': [], 'warnings': []}
        self.task = AnalysisTask.objects.create(tenant_id=self.tenant.pk, owner_id=self.user.pk,
            scenario='contract_autofill', scenario_version=1, configuration=self.config, status='succeeded',
            idempotency_key='simulation-fixture', input_hash='fixture', sources=[{'id': 'text:1', 'name': '模拟资料'}],
            encrypted_input=encrypt(json.dumps({'sources': [{'id': 'text:1', 'text': text}]})),
            result=validate_output('contract_autofill', json.dumps(output, ensure_ascii=False), [{'id': 'text:1', 'text': text}]))
        self.client = self.client_for(self.user)

    def client_for(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(user)))
        return client

    def draft(self):
        response = self.client.post('/api/ai/contracts/drafts/',
            {'task_id': str(self.task.pk), 'project_id': self.refs['project'].pk}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        result = response.data['data']
        self.assertTrue(result['can_save'], result['issues'])
        self.assertTrue(result['simulation'])
        self.assertFalse(result['business_connected'])
        self.assertEqual(result['values']['including_tax_amount'], '1090000.00')
        self.assertEqual(result['values']['excluding_tax_amount'], '1000000.00')
        return result

    def confirm(self, draft):
        return self.client.post(f'/api/ai/contracts/drafts/{draft["id"]}/confirm/',
            {'revision': draft['revision'], 'preview_hash': draft['preview_hash'], 'confirm': True}, format='json')

    def test_default_disabled_and_nonlocal_cannot_enable_simulation(self):
        with override_settings(AI_CONTRACT_SIMULATION=False, AI_CONTRACT_BACKEND='ai.contracts.business.UnconnectedBackend'):
            self.assertIsInstance(business.backend(), business.UnconnectedBackend)
        with override_settings(LOCAL_MODE=False):
            with self.assertRaises(AIError):
                business.backend()
            with self.assertRaises(AIError):
                SimulationBackend().save(self.user, self.tenant.pk, 'contract', {}, [], {}, 'denied')

    def test_confirm_persists_mapped_master_and_terms_without_real_save_claim(self):
        draft = self.draft()
        with indexed_events():
            response = self.confirm(draft)
        self.assertEqual(response.status_code, 200, response.data)
        result = response.data['data']
        self.assertTrue(result['simulation_saved'])
        self.assertFalse(result['business_saved'])
        record = SimulationContract.objects.get()
        self.assertTrue(record.number.startswith('SIM-HT-'))
        self.assertNotEqual(record.number, 'FILE-001')
        self.assertEqual(record.status, '0')
        self.assertEqual(record.terms.count(), 2)
        master = json.loads(decrypt(record.encrypted_document))['mapped_master']
        self.assertEqual(master['applicant_id'], self.user.pk)
        self.assertEqual(master['tenant_id'], self.tenant.pk)
        self.assertEqual(master['contract_number'], 'FILE-001')
        self.assertEqual(master['number'], record.number)
        self.assertEqual(master['status'], '0')
        term = json.loads(decrypt(record.terms.first().encrypted_document))['mapped_term']
        self.assertEqual(term['contract_id'], record.pk)
        self.assertEqual(term['pay_rate'], '30')
        self.assertEqual(term['description'], '签约后支付30%')
        self.assertEqual(record.terms.last().sequence, 2)
        self.assertNotIn('模拟合同', record.encrypted_document)
        self.assertTrue(RuntimeLog.objects.filter(event_code='contract.simulation.succeeded', task_id=self.task.pk).exists())
        self.assertFalse(RuntimeLog.objects.filter(event_code='contract.simulation.failed').exists())
        read = self.client.get(f'/api/ai/contracts/simulations/{record.pk}/').data['data']
        self.assertEqual(read['status_label'], '待提交')
        self.assertEqual(len(read['terms']), 2)
        self.assertFalse(read['business_saved'])

    def test_duplicate_confirmation_and_changed_idempotent_payload(self):
        draft = self.draft()
        first = self.confirm(draft)
        second = self.confirm(draft)
        self.assertEqual(first.data['data']['business_record'], second.data['data']['business_record'])
        self.assertEqual(SimulationContract.objects.count(), 1)
        self.assertEqual(SimulationTerm.objects.count(), 2)
        record = SimulationContract.objects.get()
        payload = json.loads(decrypt(record.encrypted_document))
        payload['values']['name'] = '更改后的名称'
        with self.assertRaises(AIError) as error:
            SimulationBackend().save(self.user, self.tenant.pk, 'contract', payload['values'], payload['terms'], {}, record.idempotency_key)
        self.assertEqual(error.exception.code, 'idempotency_conflict')

    def test_failure_on_second_term_rolls_back_master_and_first_term_then_retries(self):
        draft = self.draft()
        create = SimulationTerm.objects.create
        def fail_second(**values):
            if values['sequence'] == 2:
                raise RuntimeError('private-simulation-error')
            return create(**values)
        with indexed_events(), patch('ai.contracts.simulation.SimulationTerm.objects.create', side_effect=fail_second):
            response = self.confirm(draft)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(SimulationContract.objects.count(), 0)
        self.assertEqual(SimulationTerm.objects.count(), 0)
        self.assertEqual(ContractDraft.objects.get().status, 'submitting')
        self.assertTrue(RuntimeLog.objects.filter(event_code='contract.simulation.failed').exists())
        self.assertNotIn('private-simulation-error', ' '.join(RuntimeLog.objects.values_list('search_text', flat=True)))
        result = self.confirm(draft)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(SimulationContract.objects.count(), 1)
        self.assertEqual(SimulationTerm.objects.count(), 2)

    def test_lost_ack_after_commit_reuses_the_same_simulated_record(self):
        draft = self.draft()
        save = SimulationBackend.save
        def lose_ack(adapter, *args, **kwargs):
            save(adapter, *args, **kwargs)
            raise TimeoutError('private-ack-error')
        with patch.object(SimulationBackend, 'save', lose_ack):
            response = self.confirm(draft)
        self.assertEqual(response.status_code, 503)
        number = SimulationContract.objects.get().number
        self.assertEqual(ContractDraft.objects.get().status, 'submitting')
        result = self.confirm(draft)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data['data']['business_record']['number'], number)
        self.assertEqual(SimulationContract.objects.count(), 1)
        self.assertEqual(SimulationTerm.objects.count(), 2)

    def test_permission_revoked_before_confirmation_blocks_saving(self):
        draft = self.draft()
        self.refs['project'].is_active = False
        self.refs['project'].save()
        result = self.confirm(draft)
        self.assertEqual(result.status_code, 403, result.data)
        self.assertEqual(SimulationContract.objects.count(), 0)

    def test_foreign_users_cannot_read_draft_or_receipt(self):
        draft = self.draft()
        self.assertEqual(self.confirm(draft).status_code, 200)
        record = SimulationContract.objects.get()
        for user in (self.other, self.colleague):
            client = self.client_for(user)
            self.assertEqual(client.get(f'/api/ai/contracts/drafts/{draft["id"]}/').status_code, 404)
            self.assertEqual(client.get(f'/api/ai/contracts/simulations/{record.pk}/').status_code, 404)
        self.assertEqual(APIClient().get(f'/api/ai/contracts/simulations/{record.pk}/').status_code, 401)

    def test_missing_reference_candidates_can_be_selected_without_automatic_adoption(self):
        result = self.draft()
        bank = result['fields']['vendor_bank_id']
        self.assertTrue(bank['candidates'])
        self.assertIsNone(bank['value'])
        self.assertEqual(bank['status'], 'missing')

    def test_read_only_actor_and_direct_adapter_validation_cannot_be_bypassed(self):
        draft = self.draft()
        result = self.client.patch(f'/api/ai/contracts/drafts/{draft["id"]}/',
            {'revision': draft['revision'], 'values': {'applicant_id': self.other.pk}}, format='json')
        self.assertEqual(result.status_code, 400)
        values = dict(draft['values'], tax_amount='1.00')
        with self.assertRaises(AIError):
            SimulationBackend().save(self.user, self.tenant.pk, 'contract', values, draft['terms'], {}, 'invalid-money')
        self.assertEqual(SimulationContract.objects.count(), 0)

    def test_saved_simulation_stays_simulated_after_content_cleanup_or_mode_switch(self):
        draft = self.draft()
        self.assertEqual(self.confirm(draft).status_code, 200)
        obj = ContractDraft.objects.get()
        obj.encrypted_document = ''
        obj.save()
        with override_settings(AI_CONTRACT_SIMULATION=False, AI_CONTRACT_BACKEND='ai.contracts.business.UnconnectedBackend'):
            result = services.preview(obj, self.user, self.tenant.pk)[0]
        self.assertTrue(result['simulation_saved'])
        self.assertFalse(result['business_saved'])

    def test_seed_is_repeatable_and_only_uses_the_selected_users_scope(self):
        before = SimulationReference.objects.count()
        call_command('init_contract_simulation', username=self.user.username, stdout=io.StringIO())
        self.assertEqual(SimulationReference.objects.count(), before)
        other_refs = seed(self.other, self.other_tenant.pk)
        self.assertNotEqual(self.refs['project'].pk, other_refs['project'].pk)
        candidates = SimulationBackend().candidates(self.user, self.tenant.pk, 'contract', 'project_id', '', None, {})
        self.assertEqual([row['id'] for row in candidates], [self.refs['project'].pk])

    def test_demo_draft_is_ready_repeatable_and_does_not_call_model_or_save(self):
        with patch('ai.services.provider.complete') as provider:
            for _ in range(2):
                call_command('init_contract_simulation', username=self.user.username, demo_draft=True, stdout=io.StringIO())
        provider.assert_not_called()
        conversation = AgentConversation.objects.get()
        document = json.loads(decrypt(conversation.encrypted_document))
        self.assertIn('没有调用模型', document['messages'][0]['content'])
        self.assertEqual(len(document['drafts']), 1)
        draft = ContractDraft.objects.get(pk=document['drafts'][0])
        result = services.preview(draft, self.user, self.tenant.pk)[0]
        self.assertTrue(result['can_save'], result['issues'])
        self.assertEqual(len(result['terms']), 2)
        self.assertEqual(SimulationContract.objects.count(), 0)
