"""用真实 Agno 工具循环及隔离数据库验证助手边界，不调用模型。"""
import json
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, SimpleTestCase
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from ai import agent, provider
from ai.errors import AIError
from ai.models import AgentConversation, ModelConfiguration, ScenarioSetting, CallAttempt
from ai.security import encrypt
from ai.tests.host.models import Tenant, User


def turn(content=None, name=None, arguments=None):
    return ({'content': content, 'tool_calls': ([{'id': 'call_' + uuid.uuid4().hex, 'type': 'function',
        'function': {'name': name, 'arguments': json.dumps(arguments or {})}}] if name else [])},
        {'input_tokens': 10, 'output_tokens': 5})


class AgentTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name='A')
        self.user = User.objects.create_user(username='agent-user', tenant_id=self.tenant)
        self.other = User.objects.create_user(username='other-agent-user', tenant_id=self.tenant)
        self.config = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='agent-model',
            base_url='https://models.example.com/v1', model='tool-model', encrypted_api_key=encrypt('test-key'))
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(self.user)))

    def create(self):
        response = self.client.post('/api/ai/agent/conversations/', {}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return response.data['data']['id']

    def send(self, conversation_id, message='你好', key=None, files=None):
        values = {'message': message, 'request_id': str(key or uuid.uuid4())}
        if files:
            values['files'] = files
        return self.client.post(f'/api/ai/agent/conversations/{conversation_id}/messages/', values,
                                format='multipart' if files else 'json')

    def test_auth_and_owner_boundaries(self):
        self.assertEqual(APIClient().get('/api/ai/agent/conversations/').status_code, 401)
        conversation_id = self.create()
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(self.other)))
        self.assertEqual(self.client.get(f'/api/ai/agent/conversations/{conversation_id}/').status_code, 404)
        self.assertEqual(self.send(conversation_id).status_code, 404)
        self.assertEqual(self.client.get('/api/ai/agent/conversations/').data['data'], [])

    def test_tenant_header_and_model_selection(self):
        other_tenant = Tenant.objects.create(name='B')
        self.assertEqual(self.client.get('/api/ai/agent/options/', HTTP_TENANT_ID=str(other_tenant.pk)).status_code, 403)
        options = self.client.get('/api/ai/agent/options/').data['data']
        self.assertEqual(set(options['models'][0]), {'id', 'name', 'model'})
        self.assertEqual(self.client.post('/api/ai/agent/conversations/', {'configuration_id': 99999}, format='json').status_code, 503)

    def test_disabled_binding_cannot_be_bypassed(self):
        ScenarioSetting.objects.create(tenant_id=self.tenant.pk, scenario='business_agent', configuration=self.config, is_enabled=False)
        self.assertEqual(self.client.post('/api/ai/agent/conversations/', {'configuration_id': self.config.pk}, format='json').status_code, 403)

    def test_existing_conversation_obeys_later_disable_and_idle_cleanup(self):
        conversation_id = self.create()
        ScenarioSetting.objects.create(tenant_id=self.tenant.pk, scenario='business_agent', configuration=self.config, is_enabled=False)
        with patch('ai.services.provider.complete') as model:
            self.assertEqual(self.send(conversation_id).status_code, 403)
            model.assert_not_called()
        from ai.services import cleanup
        AgentConversation.objects.filter(pk=conversation_id).update(updated_at=timezone.now() - timedelta(days=8))
        cleanup()
        self.assertFalse(AgentConversation.objects.filter(pk=conversation_id).exists())

    def test_real_agent_tool_loop_with_gateway_quota_and_encrypted_files(self):
        conversation_id = self.create()
        def complete(configuration, api_key, messages, tools=None):
            self.assertEqual(api_key, 'test-key')
            if messages[-1]['role'] == 'user':
                attachments = json.loads(messages[-1]['content'].split('本次附件：')[1])
                return turn(name='read_attachment', arguments={'attachment_id': attachments[0]['id']})
            self.assertEqual(messages[-1]['role'], 'tool')
            self.assertIn('合同金额十万元', messages[-1]['content'])
            return turn('附件里写明合同金额十万元。')
        with patch('ai.services.provider.complete', side_effect=complete) as model:
            response = self.send(conversation_id, '读取附件', files=[SimpleUploadedFile('合同.txt', '合同金额十万元'.encode())])
        self.assertEqual(response.status_code, 200, response.data)
        result = response.data['data']
        self.assertFalse(result['messages'][-1]['error'], result['messages'])
        self.assertEqual(result['events'][0]['name'], 'read_attachment')
        self.assertEqual(model.call_count, 2)
        self.config.refresh_from_db()
        self.assertEqual(self.config.calls_used, 2)
        self.assertEqual(CallAttempt.objects.filter(purpose='agent', status='succeeded').count(), 2)
        stored = AgentConversation.objects.get(pk=conversation_id)
        self.assertNotIn('合同金额十万元', stored.encrypted_document)
        self.assertNotIn('text', result['attachments'][0])

    def test_history_and_duplicate_request_do_not_repeat_model_calls(self):
        conversation_id, key = self.create(), uuid.uuid4()
        with patch('ai.services.provider.complete', return_value=turn('你好，我可以帮你整理合同。')) as model:
            self.assertEqual(self.send(conversation_id, key=key).status_code, 200)
            self.assertEqual(self.send(conversation_id, key=key).status_code, 200)
            self.assertEqual(model.call_count, 1)
            self.assertEqual(self.send(conversation_id, message='不同内容', key=key).status_code, 409)
        def check_history(configuration, api_key, messages, tools=None):
            self.assertTrue(any(item['role'] == 'assistant' and '整理合同' in item['content'] for item in messages))
            return turn('我记得刚才的对话。')
        with patch('ai.services.provider.complete', side_effect=check_history):
            response = self.send(conversation_id, '继续')
        self.assertFalse(response.data['data']['messages'][-1]['error'])

    def test_busy_and_received_message_cannot_repeat(self):
        conversation_id = self.create()
        AgentConversation.objects.filter(pk=conversation_id).update(busy_until=timezone.now() + timedelta(minutes=5), run_id=uuid.uuid4())
        with patch('ai.services.provider.complete') as model:
            self.assertEqual(self.send(conversation_id).status_code, 409)
            self.assertEqual(self.client.delete(f'/api/ai/agent/conversations/{conversation_id}/').status_code, 409)
            model.assert_not_called()

    def test_invalid_attachment_rejected_without_model_call(self):
        conversation_id = self.create()
        with patch('ai.services.provider.complete') as model:
            response = self.send(conversation_id, files=[SimpleUploadedFile('fake.pdf', b'not-pdf')])
            self.assertEqual(response.status_code, 400)
            model.assert_not_called()

    def test_attachment_from_other_conversation_is_not_available(self):
        conversation_id = self.create()
        calls = [turn(name='read_attachment', arguments={'attachment_id': str(uuid.uuid4())}), turn('附件不可用，请重新选择。')]
        with patch('ai.services.provider.complete', side_effect=calls):
            response = self.send(conversation_id, '读附件')
        self.assertEqual(response.data['data']['events'][0]['status'], 'failed')
        self.assertFalse(response.data['data']['messages'][-1]['error'])

    def test_gateway_error_preserves_message_and_releases_lease(self):
        conversation_id = self.create()
        with patch('ai.services.provider.complete', side_effect=AIError('model_down', '模型暂时不可用。', 503)):
            response = self.send(conversation_id)
        result = response.data['data']
        self.assertEqual(result['messages'][-1]['error'], 'model_down')
        self.assertFalse(result['busy'])
        self.assertEqual(CallAttempt.objects.get().status, 'failed')

    def test_agent_cannot_confirm_save_through_tool(self):
        conversation_id = self.create()
        with patch('ai.services.provider.complete', return_value=turn('请在草稿中核对。')) as model:
            self.send(conversation_id)
        tool_names = [item['function']['name'] for item in model.call_args.kwargs['tools']]
        self.assertNotIn('confirm_contract', tool_names)
        self.assertFalse(any('save' in name for name in tool_names))
        response = self.client.post(f'/api/ai/agent/conversations/{conversation_id}/drafts/{uuid.uuid4()}/confirm/',
            {'revision': 1, 'preview_hash': 'a' * 64, 'confirm': True}, format='json')
        self.assertEqual(response.status_code, 404)

    def test_unregistered_task_cannot_be_read_by_agent(self):
        conversation_id = self.create()
        calls = [turn(name='get_analysis_status', arguments={'task_id': str(uuid.uuid4())}),
                 turn('这项分析不在本对话中。')]
        with patch('ai.services.provider.complete', side_effect=calls):
            response = self.send(conversation_id)
        event = response.data['data']['events'][0]
        self.assertEqual(event['status'], 'failed')
        self.assertEqual(event['error_code'], 'agent_object_unavailable')


class AgentResponseTests(SimpleTestCase):
    def test_tool_turn_allows_null_text_but_ordinary_analysis_rejects_it(self):
        message = turn(name='read_attachment', arguments={'attachment_id': 'abc'})[0]
        body = {'choices': [{'message': {'role': 'assistant', **message}, 'finish_reason': 'tool_calls'}]}
        result, _ = provider.tool_response(body)
        self.assertEqual(result['tool_calls'][0]['function']['name'], 'read_attachment')
        with self.assertRaises(AIError):
            provider.response_content(body)

    def test_invalid_and_truncated_tool_turns_are_rejected(self):
        for body in ({}, {'choices': [{'message': {'content': None}, 'finish_reason': 'stop'}]},
                     {'choices': [{'message': {'content': '一半答案'}, 'finish_reason': 'length'}]},
                     {'choices': [{'message': {'tool_calls': [{'id': 'a', 'type': 'function', 'function': {'name': 'a', 'arguments': {}}}]}}]}):
            with self.assertRaises(AIError):
                provider.tool_response(body)
