"""在真实 PostgreSQL 验证主备调用及重复投递竞争。"""
from unittest import skipUnless
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from django.db import connection, close_old_connections
from django.test import TransactionTestCase
from django.apps import apps
from accounts import test_integration_postgres as fixtures
from accounts.models import User
from ai import services
from ai.errors import AIError
from ai.models import AnalysisTask, ModelConfiguration, DefaultAnalysisModel, CallAttempt


@skipUnless(connection.vendor == 'postgresql', '需要真实 PostgreSQL 行锁')
class FailoverPostgresTests(TransactionTestCase):
    available_apps = [app.name for app in apps.get_app_configs()]
    setUp = fixtures.PostgresCapacityTests.setUp

    def task(self):
        with patch('ai.services.enqueue'):
            return services.create_task(User.objects.get(pk=self.users[0]), self.tenant.pk,
                {'scenario': 'contract_extract', 'text': '合同金额100万元', 'idempotency_key': 'failover'})[0]

    def test_duplicate_workers_reserve_one_actual_call(self):
        task = self.task()
        def run(_):
            close_old_connections()
            try:
                services.run_task(task.pk)
            finally:
                close_old_connections()
        with patch('ai.services.provider.complete', side_effect=AIError('provider_quota', 'fixed')) as call:
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(run, range(4)))
        self.assertEqual(call.call_count, 1)
        self.assertEqual(CallAttempt.objects.filter(task=task).count(), 1)
        self.config.refresh_from_db()
        self.assertEqual(self.config.calls_used, 1)

    def test_competing_redeliveries_keep_three_call_budget(self):
        from datetime import timedelta
        from django.utils import timezone
        task = self.task()
        now = timezone.now()
        def run(_):
            close_old_connections()
            try:
                services.run_task(task.pk)
            finally:
                close_old_connections()
        with patch('ai.services.enqueue'), patch('ai.services.provider.complete',
                side_effect=AIError('rate_limited', 'fixed', retryable=True)) as call:
            for seconds in (0, 5, 10, 15):
                with patch('ai.services.timezone.now', return_value=now+timedelta(seconds=seconds)):
                    with ThreadPoolExecutor(max_workers=4) as pool:
                        list(pool.map(run, range(4)))
        task.refresh_from_db()
        self.config.refresh_from_db()
        self.assertEqual(call.call_count, 3)
        self.assertEqual(self.config.calls_used, 3)
        self.assertEqual(task.execution_state['counts'], {str(self.config.pk): 3})
        self.assertEqual(task.status, AnalysisTask.FAILED)

    def test_fallback_counts_and_binding_use_actual_configuration(self):
        backup = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='backup',
            base_url=self.config.base_url, model='backup', encrypted_api_key=self.config.encrypted_api_key,
            capabilities={'context_chars': 1000000}, max_output_tokens=self.config.max_output_tokens)
        DefaultAnalysisModel.objects.create(tenant_id=self.tenant.pk, configuration=self.config, fallback_configuration=backup)
        task = self.task()
        digest = task.input_hash
        with patch('ai.services.enqueue'), patch('ai.services.provider.complete', side_effect=[
                AIError('provider_quota', 'fixed'), AIError('network_unavailable', 'fixed', unknown=True)]) as call:
            services.run_task(task.pk)
            services.run_task(task.pk)
            services.run_task(task.pk)
        self.assertEqual(call.call_count, 2)
        self.config.refresh_from_db()
        backup.refresh_from_db()
        task.refresh_from_db()
        self.assertEqual((self.config.calls_used, backup.calls_used), (1, 1))
        self.assertEqual(task.input_hash, digest)
        self.assertEqual(task.configuration_id, self.config.pk)
        self.assertEqual(list(CallAttempt.objects.filter(task=task).order_by('created_at').values_list('configuration_id', flat=True)),
                         [self.config.pk, backup.pk])
