"""新任务主备绑定、延迟重投和实际配置计数回归。"""
from datetime import timedelta
from unittest.mock import patch
from django.test import TestCase
from django.utils import timezone
from ai import services
from ai.errors import AIError
from ai.models import DefaultAnalysisModel, ModelConfiguration, AnalysisTask, CallAttempt
from ai.security import encrypt
from ai.tests.test_module import ModuleTests, summary


class FailoverTaskTests(TestCase):
    setUp = ModuleTests.setUp
    client_for = ModuleTests.client_for
    make_task = ModuleTests.make_task

    def test_request_options_remain_fixed_across_fallback(self):
        self.configuration.json_mode = True
        self.configuration.save()
        self.bind()
        task = self.make_task()
        expected = self.configuration.max_output_tokens
        def response(config, key, prompt):
            self.assertEqual(config.max_output_tokens, expected)
            self.assertTrue(config.json_mode)
            if config.pk == self.configuration.pk:
                raise AIError('provider_quota', 'fixed')
            return summary(), {}
        with patch('ai.services.enqueue'), patch('ai.services.provider.complete', side_effect=response):
            self.drain(task)
        task.refresh_from_db()
        self.assertEqual(task.status, AnalysisTask.SUCCEEDED)

    def test_failure_does_not_claim_backup_generated_result(self):
        from ai.serializers import TaskSerializer
        self.bind()
        task = self.make_task()
        with patch('ai.services.enqueue'), patch('ai.services.provider.complete', side_effect=AIError('provider_quota', 'fixed')):
            self.drain(task)
        task.refresh_from_db()
        result = TaskSerializer(task).data
        self.assertFalse(result['used_fallback'])
        self.assertIsNone(result['actual_configuration_id'])
        self.assertEqual(result['original_configuration_id'], self.configuration.pk)

    def test_unknown_json_capability_blocks_structured_request(self):
        self.configuration.json_mode = True
        self.configuration.save()
        self.bind(capabilities={'context_chars': 1000000, 'json_object': None})
        task = self.make_task()
        with patch('ai.services.enqueue'), patch('ai.services.provider.complete', side_effect=AIError('provider_quota', 'fixed')) as call:
            self.drain(task)
        self.assertEqual(call.call_count, 1)

    def bind(self, **changes):
        self.backup = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='backup',
            base_url='https://models.example.com/v1', model='backup', encrypted_api_key=encrypt('fixture'),
            max_output_tokens=4096, capabilities={'context_chars': 1000000, 'json_object': True})
        for key, value in changes.items():
            setattr(self.backup, key, value)
        self.backup.save()
        return DefaultAnalysisModel.objects.create(tenant_id=self.tenant.pk,
            configuration=self.configuration, fallback_configuration=self.backup)

    def drain(self, task, steps=8):
        now = timezone.now()
        for step in range(steps):
            with patch('ai.services.timezone.now', return_value=now+timedelta(seconds=step*10)):
                services.run_task(task.pk)

    def test_primary_success_never_calls_backup(self):
        self.bind()
        task = self.make_task()
        with patch('ai.services.enqueue'), patch('ai.services.provider.complete', return_value=(summary(), {})) as call:
            self.drain(task)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(CallAttempt.objects.get().configuration_id, self.configuration.pk)
        self.backup.refresh_from_db()
        self.assertEqual(self.backup.calls_used, 0)

    def test_safe_errors_switch_once_without_retrying_primary(self):
        self.bind()
        for code in ('provider_quota', 'invalid_api_key', 'provider_permission', 'model_unavailable', 'network_unavailable'):
            with self.subTest(code=code):
                task = self.make_task(idempotency_key=code)
                digest = task.input_hash
                with patch('ai.services.enqueue'), patch('ai.services.provider.complete',
                        side_effect=[AIError(code, 'fixed', request_sent=False), (summary(), {})]) as call:
                    self.drain(task)
                self.assertEqual(call.call_count, 2)
                task.refresh_from_db()
                self.assertEqual(task.status, AnalysisTask.SUCCEEDED)
                self.assertEqual(task.configuration_id, self.configuration.pk)
                self.assertEqual(task.input_hash, digest)
                self.assertEqual(task.execution_state['actual_id'], self.backup.pk)
                self.assertEqual(task.configuration_snapshot['id'], self.backup.pk)
                self.assertEqual(task.execution_state['counts'], {str(self.configuration.pk): 1, str(self.backup.pk): 1})
        self.configuration.refresh_from_db()
        self.backup.refresh_from_db()
        self.assertEqual(self.configuration.calls_used, 5)
        self.assertEqual(self.backup.calls_used, 5)

    def test_429_exhaustion_and_both_failed_have_six_call_cap(self):
        self.bind()
        task = self.make_task()
        with patch('ai.services.enqueue'), patch('ai.services.provider.complete',
                side_effect=AIError('rate_limited', 'fixed', retryable=True)) as call:
            self.drain(task, 10)
        self.assertEqual(call.call_count, 6)
        task.refresh_from_db()
        self.assertEqual(task.status, AnalysisTask.FAILED)
        self.assertEqual(task.execution_state['counts'], {str(self.configuration.pk): 3, str(self.backup.pk): 3})

    def test_unknown_primary_and_backup_stop_replay(self):
        self.bind()
        for backup in (False, True):
            task = self.make_task(idempotency_key=str(backup))
            errors = ([AIError('provider_quota', 'fixed')] if backup else []) + [AIError('network_unavailable', 'fixed', unknown=True, retryable=True)]
            with patch('ai.services.enqueue'), patch('ai.services.provider.complete', side_effect=errors) as call:
                self.drain(task)
            self.assertEqual(call.call_count, 2 if backup else 1)
            self.assertTrue(CallAttempt.objects.filter(task=task, status='unknown').exists())

    def test_disabled_missing_capability_or_cross_tenant_backup_is_rejected(self):
        binding = self.bind()
        for changes in ({'is_enabled': False}, {'capabilities': {}}, {'tenant_id': self.other_tenant.pk},
                        {'max_output_tokens': 1}, {'encrypted_api_key': ''}, {'protocol': 'embeddings'}):
            original = {key: getattr(self.backup, key) for key in changes}
            for key, value in changes.items():
                setattr(self.backup, key, value)
            self.backup.save()
            task = self.make_task(idempotency_key=str(changes))
            with patch('ai.services.enqueue'), patch('ai.services.provider.complete', side_effect=AIError('provider_quota', 'fixed')) as call:
                self.drain(task)
            self.assertEqual(call.call_count, 1)
            for key, value in original.items():
                setattr(self.backup, key, value)
            self.backup.save()

    def test_binding_change_does_not_rebind_queued_task(self):
        binding = self.bind()
        task = self.make_task()
        binding.configuration, binding.fallback_configuration = self.backup, None
        binding.save()
        with patch('ai.services.enqueue'), patch('ai.services.provider.complete',
                side_effect=[AIError('provider_quota', 'fixed'), (summary(), {})]):
            self.drain(task)
        task.refresh_from_db()
        self.assertEqual(task.configuration_id, self.configuration.pk)
        self.assertEqual(task.execution_state['actual_id'], self.backup.pk)

    def test_historical_task_is_not_assumed_default(self):
        self.bind()
        task = self.make_task()
        task.execution_state = {}
        task.save(update_fields=['execution_state'])
        with patch('ai.services.provider.complete', side_effect=AIError('provider_quota', 'fixed')) as call:
            self.drain(task)
        self.assertEqual(call.call_count, 1)

    def test_default_api_clear_and_reject_same_or_foreign(self):
        self.bind()
        client = self.client_for(self.admin)
        path = '/api/ai/default-model/'
        result = client.put(path, {'configuration_id': self.configuration.pk, 'fallback_configuration_id': None}, format='json')
        self.assertEqual(result.status_code, 200)
        self.assertIsNone(DefaultAnalysisModel.objects.get(tenant_id=self.tenant.pk).fallback_configuration_id)
        result = client.put(path, {'configuration_id': self.configuration.pk, 'fallback_configuration_id': self.configuration.pk}, format='json')
        self.assertEqual(result.status_code, 400)
