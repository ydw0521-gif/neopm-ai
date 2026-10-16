"""助手通过真实合同草稿流程完成隔离业务主从落单，模型由受控响应替代。"""
import json
import uuid
from unittest.mock import patch
from django.test import TestCase
from ai.models import AnalysisTask, AgentConversation
from ai import agent
from contract_tests import test_backend as fixtures
from contract_tests.host.models import Contract, Term


def tool(name, arguments):
    return ({'content': None, 'tool_calls': [{'id': 'call_' + uuid.uuid4().hex, 'type': 'function',
             'function': {'name': name, 'arguments': json.dumps(arguments)}}]}, {})


class AgentContractTests(TestCase):
    setUp = fixtures.BackendTests.setUp
    master = fixtures.BackendTests.master
    client_for = fixtures.BackendTests.client_for

    def test_agent_draft_confirm_and_duplicate_save(self):
        response = self.client.post('/api/ai/agent/conversations/', {'configuration_id': self.config.pk}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        conversation_id = response.data['data']['id']
        conversation = AgentConversation.objects.get(pk=conversation_id)
        document = agent.decode(conversation)
        document['tasks'].append(str(self.task.pk))
        conversation.encrypted_document = agent.encode(document)
        conversation.save()
        turns = [tool('create_contract_draft', {'task_id': str(self.task.pk)}),
                 ({'content': '合同草稿已整理，请核对后创建。', 'tool_calls': []}, {})]
        with patch('ai.services.provider.complete', side_effect=turns):
            response = self.client.post(f'/api/ai/agent/conversations/{conversation_id}/messages/',
                {'message': '整理刚才合同的录入草稿。', 'request_id': str(uuid.uuid4())}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data['data']['messages'][-1]['error'], response.data)
        draft = response.data['data']['drafts'][0]
        self.assertTrue(draft['can_save'], draft['issues'])
        self.assertEqual(Contract.objects.count(), 0)
        url = f'/api/ai/agent/conversations/{conversation_id}/drafts/{draft["id"]}/confirm/'
        body = {'revision': draft['revision'], 'preview_hash': draft['preview_hash'], 'confirm': True}
        for _ in range(2):
            response = self.client.post(url, body, format='json')
            self.assertEqual(response.status_code, 200, response.data)
            self.assertTrue(response.data['data']['business_saved'])
        self.assertEqual(Contract.objects.count(), 1)
        self.assertEqual(Term.objects.count(), 1)

    def test_async_analysis_tool_registers_task_even_if_next_model_call_fails(self):
        conversation = agent.create(self.user, self.tenant.pk, self.config.pk)
        document = agent.decode(conversation)
        attachment_id = str(uuid.uuid4())
        document['attachments'][attachment_id] = {'name': '合同.txt', 'text': fixtures.TEXT}
        conversation.encrypted_document = agent.encode(document)
        conversation.save()
        from ai.errors import AIError
        with patch('ai.services.provider.complete', side_effect=[tool('analyze_contract', {'attachment_id': attachment_id}),
                AIError('provider_timeout', '模型超时。', 504)]):
            response = self.client.post(f'/api/ai/agent/conversations/{conversation.pk}/messages/',
                {'message': '录入合同', 'request_id': str(uuid.uuid4())}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(response.data['data']['tasks']), 1)
        self.assertEqual(response.data['data']['messages'][-1]['error'], 'provider_timeout')
        task = AnalysisTask.objects.get(pk=response.data['data']['tasks'][0]['id'])
        self.assertEqual(task.owner_id, self.user.pk)
        self.assertEqual(task.scenario, 'contract_autofill')
        self.assertFalse(response.data['data']['busy'])
