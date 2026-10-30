"""使用真实日志索引与 Agent 循环验证工具关联、失败记录及任务追踪。"""
import uuid
from unittest.mock import Mock, patch

from django.test import TestCase, override_settings
from rest_framework.exceptions import PermissionDenied, ValidationError

from ai import agent
from ai.agent_tools import ToolContext, build_tools
from ai.agent_tools.registry import wrap_tool
from ai.contracts import services as contracts
from ai.errors import AIError
from contract_tests import test_backend as fixtures
from contract_tests.test_agent_contract import tool
from ops.events import CONTEXT, log_context
from ops.models import RuntimeLog
from contract_tests.helpers import indexed_events


class AgentToolLoggingTests(TestCase):
    setUp = fixtures.BackendTests.setUp
    master = fixtures.BackendTests.master
    client_for = fixtures.BackendTests.client_for

    def context(self, task=True):
        conversation = agent.create(self.user, self.tenant.pk, self.config.pk)
        request_id, attachment_id = uuid.uuid4(), str(uuid.uuid4())
        document = agent.decode(conversation)
        document['attachments'][attachment_id] = {'name': '资料.txt', 'text': fixtures.TEXT}
        if task:
            document['tasks'].append(str(self.task.pk))
        conversation.encrypted_document = agent.encode(document)
        conversation.run_id = request_id
        conversation.save()
        return ToolContext(conversation, self.user, self.tenant.pk, document, request_id, lambda: None), attachment_id

    def functions(self, context):
        return {function.__name__: function for function in build_tools(context)}

    def test_http_agent_logs_correlate_run_tool_and_search(self):
        conversation = agent.create(self.user, self.tenant.pk, self.config.pk)
        document = agent.decode(conversation)
        document['tasks'].append(str(self.task.pk))
        conversation.encrypted_document = agent.encode(document)
        conversation.save()
        run_id = str(uuid.uuid4())
        turns = [tool('get_analysis_status', {'task_id': str(self.task.pk)}),
                 ({'content': '分析已完成。', 'tool_calls': []}, {})]
        with indexed_events(), patch('ai.services.provider.complete', side_effect=turns):
            response = self.client.post(f'/api/ai/agent/conversations/{conversation.pk}/messages/',
                {'message': '查询分析进度', 'request_id': run_id}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        logs = list(RuntimeLog.objects.filter(event_code__startswith='agent.').order_by('created_at'))
        self.assertEqual([record.event_code for record in logs],
            ['agent.run.started', 'agent.tool.started', 'agent.tool.succeeded', 'agent.run.succeeded'])
        for record in logs:
            self.assertEqual(record.metadata['agent_run_id'], run_id)
            self.assertEqual(record.metadata['conversation_id'], str(conversation.pk))
            self.assertEqual(str(record.request_id), response['X-Request-ID'])
            self.assertEqual(record.tenant_id, self.tenant.pk)
            self.assertEqual(record.actor_id, self.user.pk)
        start, end = logs[1:3]
        self.assertEqual(start.metadata['tool_call_id'], end.metadata['tool_call_id'])
        self.assertEqual(end.task_id, self.task.pk)
        self.assertEqual(end.metadata['tool_name'], 'get_analysis_status')
        self.assertEqual(end.metadata['tool_module'], 'tasks')
        self.assertGreaterEqual(end.metadata['duration_ms'], 0)
        self.assertEqual(end.metadata['status'], 'succeeded')
        self.assertIsNone(logs[-1].task_id)
        self.user.is_superuser = True
        self.user.save()
        result = self.client.get('/api/ops/logs/', {'task_id': str(self.task.pk), 'category': 'business'}).data['data']
        self.assertEqual({str(item['id']) for item in result['items']}, {str(start.pk), str(end.pk)})
        self.assertTrue(all(item['step_label'] for item in result['items']))
        self.assertTrue(self.client.get('/api/ops/logs/', {'q': end.metadata['tool_call_id']}).data['data']['total'])

    def test_submitted_task_is_linked_and_next_tool_does_not_inherit_it(self):
        context, attachment_id = self.context(task=False)
        functions = self.functions(context)
        original = dict(CONTEXT.get())
        with indexed_events(), log_context(request_id=str(uuid.uuid4()), task_id=str(self.task.pk)):
            result = functions['analyze_contract'](attachment_id=attachment_id)
            self.assertEqual(CONTEXT.get()['task_id'], str(self.task.pk))
            functions['read_attachment'](attachment_id=attachment_id)
        self.assertEqual(CONTEXT.get(), original)
        end = RuntimeLog.objects.get(event_code='agent.tool.succeeded', metadata__tool_name='analyze_contract')
        self.assertEqual(str(end.task_id), result['task_id'])
        created = RuntimeLog.objects.get(event_code='task.created')
        self.assertEqual(created.metadata['tool_call_id'], end.metadata['tool_call_id'])
        self.assertEqual(created.metadata['agent_run_id'], str(context.request_id))
        for record in RuntimeLog.objects.filter(metadata__tool_name='read_attachment'):
            self.assertIsNone(record.task_id)
        self.assertEqual(len({item.metadata['tool_call_id'] for item in RuntimeLog.objects.filter(
            event_code='agent.tool.started')}), 2)

    def test_draft_only_tool_is_linked_to_its_original_task(self):
        context, _ = self.context()
        draft, _ = contracts.create(self.user, self.tenant.pk, {'task_id': str(self.task.pk)})
        context.document['drafts'].append(str(draft.pk))
        with indexed_events():
            self.functions(context)['get_contract_draft'](draft_id=str(draft.pk))
        logs = RuntimeLog.objects.filter(event_code__startswith='agent.tool.')
        self.assertEqual(logs.count(), 2)
        for record in logs:
            self.assertEqual(record.task_id, self.task.pk)
            self.assertEqual(record.metadata['draft_id'], str(draft.pk))
            self.assertNotIn('task_status', record.metadata)

    def test_unregistered_task_logs_warning_without_foreign_association(self):
        context, _ = self.context(task=False)
        with indexed_events():
            result = self.functions(context)['get_analysis_status'](task_id=str(self.task.pk))
        self.assertEqual(result['error'], 'agent_object_unavailable')
        end = RuntimeLog.objects.get(event_code='agent.tool.failed')
        self.assertIsNone(end.task_id)
        self.assertEqual(end.level, 'WARNING')
        self.assertEqual(end.error_code, 'agent_object_unavailable')
        self.assertEqual(context.document['events'][-1]['status'], 'failed')
        self.assertFalse(RuntimeLog.objects.filter(event_code='agent.tool.succeeded').exists())

    def test_permission_failure_is_logged_and_stops_execution(self):
        context, _ = self.context()
        context.check = Mock(side_effect=PermissionDenied('账号权限已收回'))
        with indexed_events(), patch('ai.agent_tools.tasks.get_task') as get_task:
            # 使用真实方法的包装器保留工具名称和签名。
            from ai.agent_tools.tasks import TaskTools
            function = wrap_tool(context, TaskTools(context).get_analysis_status, '查询分析进度')
            with self.assertRaises(PermissionDenied):
                function(task_id=str(self.task.pk))
            get_task.assert_not_called()
        end = RuntimeLog.objects.get(event_code='agent.tool.failed')
        self.assertEqual(end.error_code, 'permission_denied')
        self.assertEqual(end.metadata['stage'], 'check')
        self.assertEqual(end.level, 'WARNING')

    def test_persistence_failure_is_not_reported_as_tool_success(self):
        context, attachment_id = self.context(task=False)
        with indexed_events(), patch.object(context, 'persist', side_effect=AIError('agent_run_expired', '已失效', 409)):
            with self.assertRaises(AIError):
                self.functions(context)['analyze_contract'](attachment_id=attachment_id)
        end = RuntimeLog.objects.get(event_code='agent.tool.failed')
        self.assertEqual(str(end.task_id), context.document['tasks'][0])
        self.assertEqual(end.metadata['stage'], 'persist')
        self.assertFalse(RuntimeLog.objects.filter(event_code='agent.tool.succeeded').exists())
        self.assertEqual(context.document['events'][-1]['status'], 'failed')

    @override_settings(OPS_LOG_CAPTURE_CONTENT=False)
    def test_invalid_input_and_unexpected_exceptions_are_safe_and_searchable(self):
        context, _ = self.context()
        for exception, code, level in ((ValidationError({'values': 'private-value'}), 'invalid_input', 'WARNING'),
                                        (ValueError('password=private-secret'), 'tool_failed', 'ERROR')):
            with self.subTest(code=code):
                RuntimeLog.objects.all().delete()
                def faulty_tool(values: dict) -> dict:
                    raise exception
                with indexed_events():
                    result = wrap_tool(context, faulty_tool, '测试故障')({'text': 'private-attachment'})
                end = RuntimeLog.objects.get(event_code='agent.tool.failed')
                self.assertEqual(result['error'], code)
                self.assertEqual(end.error_code, code)
                self.assertEqual(end.level, level)
                self.assertTrue(end.stack)
                self.assertEqual(end.metadata['exception_type'], type(exception).__name__)
                for record in RuntimeLog.objects.all():
                    for secret in ('private-value', 'private-secret', 'private-attachment'):
                        self.assertNotIn(secret, record.search_text)
                self.assertIn('tool_call_id', end.metadata)

    def test_failed_analysis_does_not_mean_status_query_tool_failed(self):
        context, _ = self.context()
        self.task.status = 'failed'
        self.task.error_code, self.task.error_message = 'provider_timeout', '模型超时'
        self.task.save()
        with indexed_events():
            self.functions(context)['get_analysis_status'](task_id=str(self.task.pk))
        end = RuntimeLog.objects.get(event_code='agent.tool.succeeded')
        self.assertEqual(end.metadata['task_status'], 'failed')
        self.assertEqual(end.metadata['status'], 'succeeded')

    def test_run_failure_is_logged_and_context_is_restored(self):
        conversation = agent.create(self.user, self.tenant.pk, self.config.pk)
        original = dict(CONTEXT.get())
        with indexed_events(), patch('ai.services.provider.complete', side_effect=AIError('provider_timeout', '模型超时', 504)):
            response = self.client.post(f'/api/ai/agent/conversations/{conversation.pk}/messages/',
                {'message': '帮我分析', 'request_id': str(uuid.uuid4())}, format='json')
        self.assertEqual(CONTEXT.get(), original)
        self.assertEqual(response.status_code, 200)
        record = RuntimeLog.objects.get(event_code='agent.run.failed')
        self.assertEqual(record.error_code, 'provider_timeout')
        self.assertEqual(record.metadata['status'], 'failed')
        self.assertFalse(RuntimeLog.objects.filter(event_code='agent.run.succeeded').exists())
        conversation.refresh_from_db()
        self.assertIsNone(conversation.run_id)
