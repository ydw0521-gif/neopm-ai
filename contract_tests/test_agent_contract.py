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
