import base64
import io
import json
import socket
import uuid
import zipfile
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from ai import provider, services
from ai.context import collect
from ai.errors import AIError
from ai.files import extract_file
from ai.models import AnalysisTask, CallAttempt, ModelConfiguration, ScenarioSetting
from ai.scenarios import CONTRACT_FIELDS, normalized, validate_output
from ai.security import decrypt, encrypt
from ai.tests.host.models import Contract, Tenant, TrackProject, TrackProjectProgressLog, User


def summary(source_id='text:1', quote='客户要求下周提交方案'):
    return json.dumps({'overview': '客户正在沟通方案。', 'progress': [
        {'text': '客户要求提交方案', 'source_id': source_id, 'quote': quote}],
        'customer_needs': [], 'issues': [], 'todos': [], 'suggestions': ['建议确认交付时间']}, ensure_ascii=False)


def contract_output():
    fields = {field: None for field in CONTRACT_FIELDS}
    fields['amount'] = {'raw': '100万元', 'source_id': 'text:1', 'quote': '合同金额100万元', 'alternatives': []}
    return json.dumps({'fields': fields, 'warnings': []}, ensure_ascii=False)


class ModuleTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name='A')
        self.other_tenant = Tenant.objects.create(name='B')
        self.user = User.objects.create_user(username='a', tenant_id=self.tenant)
        self.denied = User.objects.create_user(username='denied', tenant_id=self.tenant, can_view=False)
        self.admin = User.objects.create_superuser(username='admin', password='test', tenant_id=self.tenant)
        self.other = User.objects.create_user(username='b', tenant_id=self.other_tenant)
        self.configuration = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='test',
            base_url='https://models.example.com/v1', model='test-model', encrypted_api_key=encrypt('test-secret'))
        self.project = TrackProject.objects.create(tenant_id=self.tenant, name='P1', notes='项目资料')
        self.log = TrackProjectProgressLog.objects.create(tenant_id=self.tenant, track_project_id=self.project,
            notes='客户要求下周提交方案', client_log='等待方案')
        self.contract = Contract.objects.create(tenant_id=self.tenant, name='D1', terms_content='合同金额100万元')
        self.permission_patch = patch('ai.tests.host.business.permission_filter', side_effect=
            lambda user, model, qs: qs if user.can_view or user.is_superuser else qs.none())
        self.permission_patch.start()
        self.addCleanup(self.permission_patch.stop)
        self.client = self.client_for(self.user)

    def client_for(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(user)))
        return client

    def make_task(self, **changes):
        data = {'scenario': 'project_summary', 'configuration_id': self.configuration.pk,
                'idempotency_key': str(uuid.uuid4()), 'text': '客户要求下周提交方案'}
        data.update(changes)
        return services.create_task(self.user, self.tenant.pk, data)[0]

    def succeed(self, task):
        with patch('ai.services.provider.complete', return_value=(summary(), {'input_tokens': 30, 'output_tokens': 20})):
            services.run_task(str(task.pk))
        task.refresh_from_db()
        return task

    def test_jwt_required_and_debug_impersonation_is_ignored(self):
        response = APIClient().get('/api/ai/?debug=' + str(self.admin.pk))
        self.assertEqual(response.status_code, 401)
        response = self.client.get('/api/ai/configurations/?debug=' + str(self.admin.pk))
        self.assertEqual(response.status_code, 403)

    def test_tenant_header_cannot_override_authenticated_tenant(self):
        response = self.client.get('/api/ai/', HTTP_TENANT_ID=str(self.other_tenant.pk))
        self.assertEqual(response.status_code, 403)

    def test_invalid_debug_selector_is_removed_before_legacy_middleware(self):
        response = self.client.get('/api/ai/?debug=not-an-integer')
        self.assertEqual(response.status_code, 200)
        response = APIClient().get('/api/ai/?debug=not-an-integer')
        self.assertEqual(response.status_code, 401)

    def test_inactive_tenant_is_rejected(self):
        self.tenant.is_active = False
        self.tenant.save()
        self.assertEqual(self.client.get('/api/ai/').status_code, 403)

    def test_deleted_or_locked_user_is_rejected(self):
        self.user.is_locked = True
        self.user.save()
        self.assertEqual(self.client.get('/api/ai/').status_code, 403)

    @override_settings(AI_ENABLED=False)
    def test_disabled_ai_rejects_tasks_but_index_remains_available(self):
        self.assertFalse(self.client.get('/api/ai/').data['data']['enabled'])
        with self.assertRaises(AIError) as error:
            self.make_task()
        self.assertEqual(error.exception.code, 'ai_disabled')
        self.assertEqual(AnalysisTask.objects.count(), 0)

    def test_configuration_is_admin_only(self):
        self.assertEqual(self.client.get('/api/ai/configurations/').status_code, 403)
        self.assertEqual(self.client.post('/api/ai/configurations/', {}, format='json').status_code, 403)

    def test_configuration_encrypts_key_and_returns_only_mask(self):
        response = self.client_for(self.admin).post('/api/ai/configurations/', {
            'name': 'new', 'base_url': 'https://models.example.com/v1', 'model': 'model',
            'api_key': 'secret-never-return', 'tenant_id': self.other_tenant.pk}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        config = ModelConfiguration.objects.get(pk=response.data['data']['id'])
        self.assertEqual(config.tenant_id, self.tenant.pk)
        self.assertNotIn('secret-never-return', config.encrypted_api_key)
        self.assertEqual(decrypt(config.encrypted_api_key), 'secret-never-return')
        self.assertNotIn('secret-never-return', json.dumps(response.data))
        self.assertEqual(response.data['data']['api_key_mask'], '********')

    def test_mask_does_not_replace_key_and_clear_is_explicit(self):
        client = self.client_for(self.admin)
        path = '/api/ai/configurations/%s/' % self.configuration.pk
        response = client.patch(path, {'name': 'renamed', 'api_key': '********'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.configuration.refresh_from_db()
        self.assertEqual(decrypt(self.configuration.encrypted_api_key), 'test-secret')
        self.assertEqual(self.configuration.revision, 2)
        response = client.patch(path, {'clear_api_key': True}, format='json')
        self.assertEqual(response.status_code, 200)
        self.configuration.refresh_from_db()
        self.assertFalse(self.configuration.encrypted_api_key)

    def test_cross_tenant_configuration_is_inaccessible(self):
        response = self.client_for(self.other).get('/api/ai/configurations/%s/' % self.configuration.pk)
        self.assertEqual(response.status_code, 403)
        self.other.is_superuser = True
        self.other.save()
        self.assertEqual(self.client_for(self.other).get('/api/ai/configurations/%s/' % self.configuration.pk).status_code, 404)

    def test_invalid_configuration_parameters_are_rejected(self):
        path = '/api/ai/configurations/%s/' % self.configuration.pk
        for body in ({'base_url': 'http://models.example.com'}, {'max_concurrency': 0}, {'max_concurrency': 65},
                     {'response_timeout': 1000}, {'protocol': 'arbitrary'}, {'api_key': 'abc\r\ndef'}):
            response = self.client_for(self.admin).patch(path, body, format='json')
            self.assertEqual(response.status_code, 400, response.data)

    @override_settings(AI_ENCRYPTION_KEY='')
    def test_missing_encryption_key_does_not_store_plaintext(self):
        with self.assertRaises(AIError):
            encrypt('secret')

    def test_connection_test_has_no_business_content_and_is_counted(self):
        with patch('ai.services.provider.complete', return_value=('OK', {'input_tokens': 4, 'output_tokens': 1})) as call:
            response = self.client_for(self.admin).post('/api/ai/configurations/%s/test/' % self.configuration.pk)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(call.call_args.args[2], [{'role': 'user', 'content': 'Return a JSON object {"ok": true}.'}])
        self.assertEqual(CallAttempt.objects.get().purpose, 'connection_test')
        self.configuration.refresh_from_db()
        self.assertEqual(self.configuration.calls_used, 1)

    def test_scenario_binding_and_disabled_scene_cannot_be_bypassed(self):
        ScenarioSetting.objects.create(tenant_id=self.tenant.pk, scenario='project_summary',
                                      configuration=self.configuration, is_enabled=False)
        with self.assertRaises(AIError) as error:
            self.make_task()
        self.assertEqual(error.exception.code, 'scenario_disabled')

    def test_empty_input_is_rejected(self):
        with self.assertRaises(AIError) as error:
            self.make_task(text='')
        self.assertEqual(error.exception.code, 'empty_input')

    def test_text_task_is_encrypted_and_sources_have_no_body(self):
        task = self.make_task()
        self.assertNotIn('客户要求', task.encrypted_input)
        self.assertNotIn('text', task.sources[0])
        self.assertIn('客户要求', decrypt(task.encrypted_input))

    def test_same_key_is_idempotent_and_conflicting_input_is_rejected(self):
        first = self.make_task(idempotency_key='stable')
        second = self.make_task(idempotency_key='stable')
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(AnalysisTask.objects.count(), 1)
        with self.assertRaises(AIError) as error:
            self.make_task(idempotency_key='stable', text='不同输入')
        self.assertEqual(error.exception.code, 'idempotency_conflict')

    def test_api_submission_ignores_client_owner_and_tenant(self):
        response = self.client.post('/api/ai/tasks/', {'scenario': 'project_summary',
            'configuration_id': self.configuration.pk, 'idempotency_key': 'client-key', 'text': '客户要求下周提交方案',
            'owner_id': self.admin.pk, 'tenant_id': self.other_tenant.pk}, format='json')
        self.assertEqual(response.status_code, 202, response.data)
        task = AnalysisTask.objects.get()
        self.assertEqual(task.owner_id, self.user.pk)
        self.assertEqual(task.tenant_id, self.tenant.pk)

    def test_business_context_has_only_authorized_selected_records(self):
        other = TrackProject.objects.create(tenant_id=self.other_tenant, name='foreign')
        TrackProjectProgressLog.objects.create(tenant_id=self.other_tenant, track_project_id=other, notes='不得读取')
        context = collect(self.user, self.tenant.pk, {'scenario': 'project_summary',
                          'source_type': 'track_project', 'source_id': self.project.pk})
        self.assertEqual(len(context['sources']), 2)
        self.assertNotIn('不得读取', json.dumps(context, ensure_ascii=False))

    def test_context_denies_foreign_project_and_unauthorized_user(self):
        for user, tenant in ((self.denied, self.tenant.pk), (self.other, self.other_tenant.pk)):
            with self.assertRaises(AIError):
                collect(user, tenant, {'scenario': 'project_summary', 'source_type': 'track_project', 'source_id': self.project.pk})

    def test_revoked_permissions_stop_worker_before_model_call(self):
        task = self.make_task(source_type='track_project', source_id=self.project.pk)
        self.user.can_view = False
        self.user.save()
        with patch('ai.services.provider.complete') as call:
            services.run_task(str(task.pk))
        call.assert_not_called()
        task.refresh_from_db()
        self.assertEqual(task.status, 'failed')

    def test_revoked_permissions_hide_old_results_and_history(self):
        task = self.make_task(source_type='track_project', source_id=self.project.pk)
        task.status, task.result = 'succeeded', {'secret': 'business result'}
        task.save()
        self.user.can_view = False
        self.user.save()
        self.assertEqual(self.client.get('/api/ai/tasks/%s/' % task.pk).status_code, 403)
        self.assertEqual(self.client.get('/api/ai/tasks/').data['total_count'], 0)

    def test_cross_user_and_cross_tenant_task_operations_are_denied(self):
        task = self.make_task()
        for user in (self.denied, self.other, self.admin):
            client = self.client_for(user)
            path = '/api/ai/tasks/%s/' % task.pk
            self.assertEqual(client.get(path).status_code, 404)
            self.assertEqual(client.delete(path).status_code, 404)
            self.assertEqual(client.post(path + 'cancel/').status_code, 404)
            self.assertEqual(client.post(path + 'retry/', {'idempotency_key': 'new'}, format='json').status_code, 404)

    def test_worker_success_and_duplicate_delivery_call_only_once(self):
        task = self.make_task()
        with patch('ai.services.provider.complete', return_value=(summary(), {'input_tokens': 3, 'output_tokens': 2})) as call:
            services.run_task(str(task.pk))
            services.run_task(str(task.pk))
        self.assertEqual(call.call_count, 1)
        task.refresh_from_db()
        self.assertEqual(task.status, 'succeeded')
        self.assertTrue(task.result['progress'][0]['evidence_verified'])

    def test_contract_extraction_normalizes_amount_without_business_write(self):
        task = self.make_task(scenario='contract_extract', text='合同金额100万元')
        before = self.contract.terms_content
        with patch('ai.services.provider.complete', return_value=(contract_output(), {'input_tokens': 30, 'output_tokens': 20})):
            services.run_task(str(task.pk))
        task.refresh_from_db()
        self.assertEqual(task.status, 'succeeded')
        self.assertEqual(task.result['fields']['amount']['normalized'], '1000000')
        self.assertIsNone(task.result['fields']['payment_terms'])
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.terms_content, before)

    def test_invalid_output_fails_task_but_records_provider_usage(self):
        task = self.make_task()
        with patch('ai.services.provider.complete', return_value=('not json', {'input_tokens': 4, 'output_tokens': 5})):
            services.run_task(str(task.pk))
        task.refresh_from_db()
        self.assertEqual(task.error_code, 'invalid_output')
        self.assertIsNone(task.result)
        self.assertEqual(CallAttempt.objects.get().output_tokens, 5)

    def test_pending_cancel_never_calls_provider(self):
        task = services.cancel_task(self.make_task())
        with patch('ai.services.provider.complete') as call:
            services.run_task(str(task.pk))
        call.assert_not_called()
        self.assertEqual(task.status, 'cancelled')

    def test_cancel_during_call_does_not_publish_late_result(self):
        task = self.make_task()
        def complete(*args):
            services.cancel_task(task)
            return summary(), {'input_tokens': 5, 'output_tokens': 5}
        with patch('ai.services.provider.complete', side_effect=complete):
            services.run_task(str(task.pk))
        task.refresh_from_db()
        self.assertEqual(task.status, 'cancelled')
        self.assertIsNone(task.result)
        self.assertEqual(CallAttempt.objects.get().status, 'succeeded')

    def test_timeout_is_not_automatically_retried_and_usage_is_unknown(self):
        task = self.make_task()
        with patch('ai.services.provider.complete', side_effect=AIError('provider_timeout', '超时', 504, unknown=True)) as call:
            services.run_task(str(task.pk))
        self.assertEqual(call.call_count, 1)
        task.refresh_from_db()
        self.assertEqual(task.status, 'timed_out')
        self.assertEqual(CallAttempt.objects.get().status, 'unknown')

    def test_retry_after_short_wait_is_honored_outside_call(self):
        task = self.make_task()
        error = AIError('rate_limited', '限流', 503, retryable=True, retry_after=4)
        from datetime import timedelta
        now = timezone.now()
        with patch('ai.services.provider.complete', side_effect=[error, (summary(), {})]) as call, \
             patch('ai.services.time.sleep') as sleep, patch('ai.services.enqueue'):
            services.run_task(task.pk)
            task.refresh_from_db()
            self.assertEqual(task.status, AnalysisTask.PENDING)
            self.assertGreaterEqual(task.execution_state['not_before'], now.timestamp()+4)
            self.assertFalse(CallAttempt.objects.filter(status='running').exists())
            self.configuration.refresh_from_db()
            self.assertEqual(self.configuration.calls_used, 1)
            services.run_task(task.pk)  # 提前投递不能重放。
            self.assertEqual(call.call_count, 1)
            with patch('ai.services.timezone.now', return_value=now+timedelta(seconds=5)):
                services.run_task(task.pk)
            sleep.assert_not_called()
        task.refresh_from_db()
        self.assertEqual(task.status, AnalysisTask.SUCCEEDED)
        self.assertEqual(call.call_count, 2)

    def test_retry_after_long_wait_is_not_truncated(self):
        task = self.make_task()
        with patch('ai.services.provider.complete', side_effect=AIError(
                'rate_limited', '限流', 503, retryable=True, retry_after=31)) as call, \
             patch('ai.services.time.sleep') as sleep:
            services.run_task(task.pk)
        self.assertEqual(call.call_count, 1)
        sleep.assert_not_called()
        task.refresh_from_db()
        self.assertEqual(task.status, AnalysisTask.FAILED)
        self.assertEqual(task.error_code, 'rate_limited')

    def test_retryable_unknown_does_not_wait_or_replay(self):
        task = self.make_task()
        with patch('ai.services.provider.complete', side_effect=AIError(
                'rate_limited', '限流', 503, retryable=True, unknown=True, retry_after=4)) as call, \
             patch('ai.services.time.sleep') as sleep:
            services.run_task(task.pk)
        self.assertEqual(call.call_count, 1)
        sleep.assert_not_called()
        self.assertEqual(CallAttempt.objects.get(task=task).status, 'unknown')

    def test_rate_limit_retry_is_bounded_and_counted(self):
        task = self.make_task()
        with patch('ai.services.provider.complete', side_effect=AIError('rate_limited', '限流', 503, retryable=True)) as call:
            from datetime import timedelta
            now = timezone.now()
            with patch('ai.services.enqueue'):
                for seconds in (0, 5, 10):
                    with patch('ai.services.timezone.now', return_value=now+timedelta(seconds=seconds)):
                        services.run_task(str(task.pk))
        self.assertEqual(call.call_count, 3)
        self.assertEqual(CallAttempt.objects.count(), 3)
        self.configuration.refresh_from_db()
        self.assertEqual(self.configuration.calls_used, 3)

    def test_credentials_error_is_not_retried(self):
        task = self.make_task()
        with patch('ai.services.provider.complete', side_effect=AIError('invalid_api_key', '无效密钥', 503)) as call:
            services.run_task(str(task.pk))
        self.assertEqual(call.call_count, 1)

    def test_legacy_call_limit_no_longer_blocks_provider(self):
        self.configuration.call_limit = 0
        self.configuration.save()
        task = self.make_task()
        with patch('ai.services.provider.complete', side_effect=AIError('fixture_called', '受控模型响应', 503)) as call:
            services.run_task(str(task.pk))
        call.assert_called_once()
        task.refresh_from_db()
        self.assertEqual(task.error_code, 'fixture_called')
        self.configuration.refresh_from_db()
        self.assertEqual(self.configuration.calls_used, 1)

    def test_concurrency_reservation_blocks_extra_call(self):
        self.configuration.max_concurrency = 1
        self.configuration.save()
        CallAttempt.objects.create(tenant_id=self.tenant.pk, owner_id=self.user.pk, configuration=self.configuration,
                                   deadline_at=timezone.now() + timedelta(minutes=1))
        with patch('ai.services.provider.complete') as call:
            services.run_task(str(self.make_task().pk))
        call.assert_not_called()
        self.assertEqual(AnalysisTask.objects.get().error_code, 'concurrency_limit')

    def test_manual_retry_keeps_original_task(self):
        task = self.make_task()
        task.status = 'failed'
        task.save()
        new, created = services.retry_task(task, self.user, self.tenant.pk, 'retry-key')
        self.assertTrue(created)
        self.assertNotEqual(task.pk, new.pk)
        self.assertEqual(new.retry_of_id, task.pk)
        self.assertEqual(new.input_hash, task.input_hash)

    def test_broker_failure_is_visible_without_raising_into_business(self):
        task = self.make_task()
        with patch('ai.tasks.execute_analysis.apply_async', side_effect=RuntimeError('secret broker error')):
            services.enqueue(task.pk)
        task.refresh_from_db()
        self.assertEqual(task.error_code, 'queue_unavailable')
        self.assertNotIn('secret', task.error_message)

    def test_task_is_enqueued_only_on_commit(self):
        with patch('ai.services.enqueue') as enqueue:
            with self.captureOnCommitCallbacks(execute=True):
                task = self.make_task()
                enqueue.assert_not_called()
            enqueue.assert_called_once_with(task.pk)

    def test_recovery_preserves_unknown_billing_and_blocks_late_success(self):
        task = self.make_task()
        task.status, task.deadline_at = 'running', timezone.now() - timedelta(seconds=1)
        task.save()
        attempt = CallAttempt.objects.create(tenant_id=self.tenant.pk, owner_id=self.user.pk,
            configuration=self.configuration, task=task, deadline_at=task.deadline_at)
        services.recover_expired()
        services.finish_task(task.pk, 'succeeded', result={'late': True})
        task.refresh_from_db(); attempt.refresh_from_db()
        self.assertEqual(task.status, 'timed_out')
        self.assertIsNone(task.result)
        self.assertEqual(attempt.status, 'unknown')

    def test_call_window_does_not_shorten_task_budget(self):
        # 回归：调用级期限覆盖任务级期限后，模型返回结果会在整理阶段被回收命令判超时并丢弃。
        task = self.succeed(self.make_task())
        self.assertEqual(task.status, 'succeeded')
        self.assertGreater(task.deadline_at, task.started_at + timedelta(seconds=500))

    def test_task_deadline_still_covers_an_inflight_call(self):
        task = self.make_task()
        with override_settings(AI_TASK_TIMEOUT=30), patch('ai.services.provider.complete',
                return_value=(summary(), {'input_tokens': 1, 'output_tokens': 1})):
            services.run_task(str(task.pk))
        task.refresh_from_db()
        self.assertGreater(task.deadline_at, timezone.now() + timedelta(seconds=100))

    def test_cleanup_removes_ai_content_but_not_business_records(self):
        task = self.make_task()
        task.status, task.finished_at = 'succeeded', timezone.now() - timedelta(days=100)
        task.save()
        self.assertEqual(services.cleanup(), 1)
        self.assertEqual(AnalysisTask.objects.count(), 0)
        self.assertTrue(Contract.objects.filter(pk=self.contract.pk).exists())
        self.assertTrue(TrackProject.objects.filter(pk=self.project.pk).exists())

    def test_deleted_task_retains_scenario_usage_without_business_content(self):
        task = self.succeed(self.make_task())
        self.assertEqual(self.client.delete('/api/ai/tasks/%s/' % task.pk).status_code, 200)
        response = self.client.get('/api/ai/usage/', {'scenario': 'project_summary'})
        self.assertEqual(response.data['data']['calls'], 1)
        attempt = CallAttempt.objects.get()
        self.assertIsNone(attempt.task_id)
        self.assertEqual(attempt.scenario, 'project_summary')

    def test_usage_unknown_tokens_are_not_reported_as_zero(self):
        with patch('ai.services.provider.complete', return_value=('OK', {'input_tokens': None, 'output_tokens': None})):
            services.invoke(self.configuration.pk, self.tenant.pk, self.user.pk, [], purpose='connection_test')
        data = self.client.get('/api/ai/usage/').data['data']
        self.assertIsNone(data['input_tokens'])
        self.assertEqual(data['unknown_usage_calls'], 1)
        with patch('ai.services.provider.complete', return_value=('OK', {'input_tokens': 10, 'output_tokens': None})):
            services.invoke(self.configuration.pk, self.tenant.pk, self.user.pk, [], purpose='connection_test')
        data = self.client.get('/api/ai/usage/').data['data']
        self.assertEqual(data['input_tokens'], 10)
        self.assertEqual(data['unknown_usage_calls'], 2)

    def test_reparented_log_is_rejected_before_call(self):
        task = self.make_task(source_type='track_project', source_id=self.project.pk)
        other = TrackProject.objects.create(tenant_id=self.tenant, name='other')
        self.log.track_project_id = other
        self.log.save()
        with patch('ai.services.provider.complete') as call:
            services.run_task(str(task.pk))
        call.assert_not_called()
        task.refresh_from_db()
        self.assertEqual(task.error_code, 'source_unavailable')

    def test_expired_input_is_cleared_without_deleting_recent_result(self):
        task = self.make_task()
        task.status, task.finished_at, task.result = 'failed', timezone.now() - timedelta(days=8), {'retained': True}
        task.save()
        services.cleanup()
        task.refresh_from_db()
        self.assertFalse(task.encrypted_input)
        self.assertEqual(task.result, {'retained': True})
        with self.assertRaises(AIError) as error:
            services.retry_task(task, self.user, self.tenant.pk, 'retry-after-cleanup')
        self.assertEqual(error.exception.code, 'input_expired')

    def test_pending_queue_timeout_does_not_call_provider(self):
        task = self.make_task()
        AnalysisTask.objects.filter(pk=task.pk).update(created_at=timezone.now() - timedelta(hours=2))
        services.recover_expired()
        with patch('ai.services.provider.complete') as call:
            services.run_task(str(task.pk))
        call.assert_not_called()
        task.refresh_from_db()
        self.assertEqual(task.error_code, 'queue_timeout')

    def test_unexpected_configuration_error_does_not_echo_credentials(self):
        with patch('ai.serializers.encrypt', side_effect=RuntimeError('secret-internal-value')):
            response = self.client_for(self.admin).patch('/api/ai/configurations/%s/' % self.configuration.pk,
                {'api_key': 'secret-input'}, format='json')
        self.assertEqual(response.status_code, 500)
        self.assertNotIn('secret', response.content.decode())

    def test_json_renderer_does_not_execute_model_markup(self):
        task = self.succeed(self.make_task())
        task.result['overview'] = '<script>alert(1)</script>'
        task.save()
        response = self.client.get('/api/ai/tasks/%s/' % task.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/json')
        self.assertEqual(response.data['data']['result']['overview'], '<script>alert(1)</script>')

    def test_usage_filters_and_admin_scope_do_not_expose_business_body(self):
        self.succeed(self.make_task())
        client = self.client_for(self.admin)
        response = client.get('/api/ai/usage/', {'configuration_id': self.configuration.pk, 'scenario': 'project_summary'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['calls'], 1)
        self.assertNotIn('客户', json.dumps(response.data, ensure_ascii=False))
        self.assertEqual(self.client_for(self.other).get('/api/ai/usage/').data['data']['calls'], 0)

    def test_task_payload_carries_backend_scenario_name(self):
        """场景名由后端随任务一起返回，前端不再依赖本地码值表；后端未收录的场景也不能留空。"""
        task = self.make_task(scenario='contract_autofill', text='合同金额100万元')
        detail = self.client.get('/api/ai/tasks/%s/' % task.pk).data['data']
        self.assertEqual(detail['scenario_name'], '上传合同自动填单')
        listed = self.client.get('/api/ai/tasks/').data['data']
        self.assertEqual([item['scenario_name'] for item in listed if item['id'] == str(task.pk)],
            ['上传合同自动填单'])
        retired = self.make_task()
        AnalysisTask.objects.filter(pk=retired.pk).update(scenario='legacy_removed_scenario')
        self.assertEqual(self.client.get('/api/ai/tasks/%s/' % retired.pk).data['data']['scenario_name'],
            'legacy_removed_scenario')

    def test_deleted_record_is_not_analyzed(self):
        self.project.is_delete = True
        self.project.save()
        with self.assertRaises(AIError):
            self.make_task(source_type='track_project', source_id=self.project.pk)

    def test_date_range_filters_logs_and_does_not_truncate(self):
        self.log.application_date = timezone.now() - timedelta(days=10)
        self.log.save()
        context = collect(self.user, self.tenant.pk, {'scenario': 'project_summary',
            'source_type': 'track_project', 'source_id': self.project.pk,
            'date_from': (timezone.now() - timedelta(days=1)).date()})
        self.assertEqual(len(context['sources']), 1)
        with override_settings(AI_MAX_RECORDS=0):
            with self.assertRaises(AIError) as error:
                collect(self.user, self.tenant.pk, {'scenario': 'project_summary',
                    'source_type': 'track_project', 'source_id': self.project.pk})
        self.assertEqual(error.exception.code, 'context_too_large')

    def test_uploaded_file_task_uses_same_pipeline(self):
        upload = SimpleUploadedFile('contract.txt', '合同金额100万元'.encode())
        response = self.client.post('/api/ai/tasks/', {'scenario': 'contract_extract',
            'configuration_id': self.configuration.pk, 'idempotency_key': 'file-key', 'files': upload}, format='multipart')
        self.assertEqual(response.status_code, 202, response.data)
        self.assertIn('upload:1:text', decrypt(AnalysisTask.objects.get().encrypted_input))


class PureTests(SimpleTestCase):
    def test_encryption_roundtrip_and_wrong_key(self):
        encoded = encrypt('secret')
        self.assertEqual(decrypt(encoded), 'secret')
        with override_settings(AI_ENCRYPTION_KEY=base64.urlsafe_b64encode(b'b' * 32).decode()):
            with self.assertRaises(AIError):
                decrypt(encoded)

    def test_endpoint_rejects_credentials_private_ips_and_redirect_targets(self):
        for address in ('http://models.example.com', 'https://evil.example.com',
                        'https://user:pass@models.example.com', 'https://models.example.com:8443',
                        'https://models.example.com?key=secret'):
            with self.assertRaises(AIError):
                provider.endpoint(address, resolve=False)
        with patch('ai.provider.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('127.0.0.1', 443))]):
            with self.assertRaises(AIError):
                provider.endpoint('https://models.example.com')

    def test_public_address_is_pinned(self):
        with patch('ai.provider.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('8.8.8.8', 443))]):
            host, port, ip, path = provider.endpoint('https://models.example.com/v1')
        self.assertEqual((host, port, ip, path), ('models.example.com', 443, '8.8.8.8', '/v1/chat/completions'))

    def provider_call(self, body, status=200):
        configuration = SimpleNamespace(base_url='https://models.example.com/v1', model='test',
            connect_timeout=1, response_timeout=5, max_output_tokens=128)
        connection = MagicMock()
        connection.getresponse.return_value.status = status
        connection.getresponse.return_value.read1.side_effect = [json.dumps(body).encode(), b'']
        with patch('ai.provider.endpoint', return_value=('models.example.com', 443, '8.8.8.8', '/v1/chat/completions')):
            with patch('ai.provider.PinnedHTTPSConnection', return_value=connection):
                return provider.complete(configuration, 'secret', []), connection

    def test_provider_validates_content_and_usage(self):
        (content, usage), conn = self.provider_call({'choices': [{'message': {'content': 'OK'}}]})
        self.assertEqual(content, 'OK')
        self.assertIsNone(usage['input_tokens'])
        conn.close.assert_called_once()
        with self.assertRaises(AIError):
            self.provider_call({'choices': [{'message': {'content': 'partial'}, 'finish_reason': 'length'}]})

    def test_provider_error_body_and_credentials_are_not_returned(self):
        with self.assertRaises(AIError) as error:
            self.provider_call({'error': {'message': 'secret echoed by provider'}}, status=401)
        self.assertEqual(error.exception.code, 'invalid_api_key')
        self.assertNotIn('secret', str(error.exception))
        self.assertFalse(provider.provider_error(429, {'error': {'code': 'insufficient_quota'}}).retryable)

    def test_provider_timeout_has_unknown_billing(self):
        config = SimpleNamespace(base_url='https://models.example.com/v1', model='test',
            connect_timeout=1, response_timeout=5, max_output_tokens=128)
        conn = MagicMock()
        conn.request.side_effect = socket.timeout()
        with patch('ai.provider.endpoint', return_value=('models.example.com', 443, '8.8.8.8', '/v1/chat/completions')):
            with patch('ai.provider.PinnedHTTPSConnection', return_value=conn):
                with self.assertRaises(AIError) as error:
                    provider.complete(config, 'secret', [])
        self.assertTrue(error.exception.unknown)

    def test_invalid_or_fabricated_evidence_is_rejected(self):
        sources = [{'id': 'text:1', 'text': '客户要求下周提交方案'}]
        for content in ('[]', 'not json', summary(source_id='nonexistent'), summary(quote='编造的原文')):
            with self.assertRaises(AIError):
                validate_output('project_summary', content, sources)

    def test_contract_missing_fields_and_nonliteral_raw_are_kept_for_review(self):
        empty = validate_output('contract_extract', '{"fields":{},"warnings":[]}', [])
        self.assertTrue(all(value is None for value in empty['fields'].values()))
        data = json.loads(contract_output())
        data['fields']['amount']['raw'] = '999万元'
        result = validate_output('contract_extract', json.dumps(data), [{'id': 'text:1', 'text': '合同金额100万元'}])
        self.assertEqual(result['fields']['amount']['raw'], '999万元')
        self.assertTrue(result['fields']['amount']['needs_review'])
        self.assertFalse(result['fields']['amount']['evidence_verified'])

    def test_amount_normalization_is_deterministic_and_conservative(self):
        self.assertEqual(normalized('amount', '￥1,000元'), '1000')
        self.assertEqual(normalized('amount', '2亿元'), '200000000')
        self.assertEqual(normalized('tax_rate', '6%'), '6')
        self.assertIsNone(normalized('amount', '壹佰万元'))
        self.assertIsNone(normalized('amount', '6%'))

    def test_text_and_docx_extract_without_external_calls(self):
        self.assertEqual(extract_file('a.txt', b'hello')[0]['text'], 'hello')
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('[Content_Types].xml', '<Types/>')
            archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>contract</w:t></w:r></w:p></w:body></w:document>')
        self.assertEqual(extract_file('a.docx', buffer.getvalue())[0]['text'], 'contract')

    def test_invalid_empty_and_mismatched_files_are_rejected(self):
        for name, raw in (('a.txt', b'\x00binary'), ('a.txt', b'%PDF-not-text'),
                          ('a.pdf', b'not pdf'), ('a.docx', b'not zip'), ('a.exe', b'x'), ('a.txt', b' ')):
            with self.assertRaises(AIError):
                extract_file(name, raw)

    def test_file_and_context_limits_reject_instead_of_truncating(self):
        with override_settings(AI_MAX_FILE_BYTES=5):
            self.assertEqual(extract_file('a.txt', b'12345')[0]['text'], '12345')
            with self.assertRaises(AIError):
                extract_file('a.txt', b'123456')
        with override_settings(AI_MAX_CONTEXT_CHARS=5):
            with self.assertRaises(AIError):
                extract_file('a.txt', b'123456')

    def test_scan_pdf_reports_ocr_required(self):
        from pypdf import PdfWriter
        writer = PdfWriter(); writer.add_blank_page(width=100, height=100)
        buffer = io.BytesIO(); writer.write(buffer)
        with self.assertRaises(AIError) as error:
            extract_file('scan.pdf', buffer.getvalue())
        self.assertEqual(error.exception.code, 'ocr_required')

    def test_text_pdf_is_extracted_and_encrypted_pdf_is_rejected(self):
        from pypdf import PdfWriter
        from pypdf.generic import NameObject, DictionaryObject, DecodedStreamObject
        writer = PdfWriter(); page = writer.add_blank_page(width=200, height=200)
        font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                                 NameObject('/BaseFont'): NameObject('/Helvetica')})
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        content = DecodedStreamObject(); content.set_data(b'BT /F1 12 Tf 20 20 Td (Contract 100) Tj ET')
        page[NameObject('/Contents')] = content
        buffer = io.BytesIO(); writer.write(buffer)
        segments = extract_file('a.pdf', buffer.getvalue())
        self.assertIn('Contract 100', segments[0]['text'])
        self.assertEqual(segments[0]['location'], 'page:1')
        writer.encrypt('password'); buffer = io.BytesIO(); writer.write(buffer)
        with self.assertRaises(AIError) as error:
            extract_file('a.pdf', buffer.getvalue())
        self.assertEqual(error.exception.code, 'encrypted_file')

    def test_docx_entities_and_expanded_size_are_rejected(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('[Content_Types].xml', '<Types/>')
            archive.writestr('word/document.xml', '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///secret">]><foo>&xxe;</foo>')
        with self.assertRaises(AIError):
            extract_file('a.docx', buffer.getvalue())
        with override_settings(AI_MAX_EXPANDED_BYTES=10):
            with self.assertRaises(AIError) as error:
                extract_file('a.docx', buffer.getvalue())
        self.assertEqual(error.exception.code, 'file_too_large')

    def test_redirect_is_not_followed(self):
        with self.assertRaises(AIError) as error:
            self.provider_call({'redirect': 'https://evil.example.com'}, status=302)
        self.assertEqual(error.exception.code, 'provider_error')

    def test_tls_connects_to_pinned_ip_with_original_hostname(self):
        connection = provider.PinnedHTTPSConnection('models.example.com', 443, '8.8.8.8', 5)
        context = MagicMock()
        connection._context = context
        with patch('ai.provider.socket.create_connection') as connect:
            connection.connect()
        connect.assert_called_once_with(('8.8.8.8', 443), 5)
        context.wrap_socket.assert_called_once_with(connect.return_value, server_hostname='models.example.com')
        connection.close()
