"""Agent 切换保持工具结果，不重放整轮。"""
from unittest.mock import patch
from django.test import TestCase
from ai.tests import test_agent as fixtures
from ai.models import DefaultAnalysisModel, ModelConfiguration, CallAttempt
from ai.errors import AIError


class AgentFailoverTests(TestCase):
    setUp = fixtures.AgentTests.setUp
    create = fixtures.AgentTests.create
    send = fixtures.AgentTests.send

    def bind(self, **caps):
        backup = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='backup',
            base_url=self.config.base_url, model='backup', encrypted_api_key=self.config.encrypted_api_key,
            capabilities={'context_chars': 1000000, 'tools': True, 'tool_history': True, **caps})
        DefaultAnalysisModel.objects.create(tenant_id=self.tenant.pk, configuration=self.config, fallback_configuration=backup)
        return backup

    def test_safe_fallback_does_not_repeat_completed_tool(self):
        backup = self.bind()
        conversation = self.create()
        calls = []
        def lookup():
            """读取已授权业务状态。"""
            calls.append('executed')
            return 'retained-tool-result'
        with patch('ai.agent.build_tools', return_value=[lookup]), patch('ai.services.provider.complete', side_effect=[
                fixtures.turn(name='lookup'), AIError('provider_quota', 'fixed'), fixtures.turn('已完成')]) as model:
            result = self.send(conversation)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(calls, ['executed'])
        self.assertEqual(model.call_count, 3)
        self.assertEqual(model.call_args.args[0].pk, backup.pk)
        self.assertIn('retained-tool-result', str(model.call_args.args[2]))
        self.assertEqual(CallAttempt.objects.filter(configuration=backup).count(), 1)

    def test_unknown_never_uses_backup(self):
        backup = self.bind()
        conversation = self.create()
        with patch('ai.services.provider.complete', side_effect=AIError('rate_limited', 'fixed', retryable=True, unknown=True)) as model:
            self.send(conversation)
        self.assertEqual(model.call_count, 1)
        self.assertFalse(CallAttempt.objects.filter(configuration=backup).exists())

    def test_missing_tools_capability_rejects_fallback(self):
        backup = self.bind(tools=None)
        conversation = self.create()
        with patch('ai.services.provider.complete', side_effect=AIError('provider_quota', 'fixed')) as model:
            self.send(conversation)
        self.assertEqual(model.call_count, 1)
        self.assertFalse(CallAttempt.objects.filter(configuration=backup).exists())
