"""真实 Redis Lua 回归；显式测试地址与随机前缀隔离，绝不 flushdb。"""
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest import skipUnless
from unittest.mock import patch
from django.test import SimpleTestCase, TestCase, override_settings
from ai import circuit
from ai.errors import AIError


@skipUnless(os.environ.get('AI_REDIS_TEST_URL'), '需要显式真实 Redis 测试地址')
class RedisCircuitTests(SimpleTestCase):
    def setUp(self):
        self.namespace = 'neopm:test:circuit:'+uuid.uuid4().hex+':'
        self.override = override_settings(AI_CIRCUIT_ENABLED=True, AI_CIRCUIT_KEY_PREFIX=self.namespace,
            AI_CIRCUIT_REDIS_URL=os.environ['AI_REDIS_TEST_URL'])
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(self.clean)
        self.assertTrue(circuit.client().ping())

    def clean(self):
        keys=list(circuit.client().scan_iter(match=self.namespace+'*'))
        if keys:
            circuit.client().delete(*keys)

    def failure(self, count=3, tenant=1, config=2, version=0):
        for _ in range(count):
            circuit.record(tenant, config, uuid.uuid4().hex, version, AIError('rate_limited','fixed'))

    def due(self):
        circuit.client().hset(self.namespace+'1:2:state', 'due', 0)

    def test_consecutive_threshold_and_tenant_configuration_isolation(self):
        self.failure(2)
        self.assertEqual(circuit.state(1,2), ('CLOSED',0))
        self.failure(1)
        self.assertEqual(circuit.state(1,2), ('OPEN',1))
        self.assertEqual(circuit.state(2,2), ('CLOSED',0))
        self.assertEqual(circuit.state(1,3), ('CLOSED',0))

    @override_settings(AI_CIRCUIT_FAILURES=99)
    def test_failure_rate_requires_minimum_samples(self):
        self.failure(5)
        self.assertFalse(circuit.blocked(1,2))
        for _ in range(5):
            circuit.record(1,2,uuid.uuid4().hex,0)
        self.assertTrue(circuit.blocked(1,2))

    def test_success_resets_consecutive_failures(self):
        self.failure(2)
        circuit.record(1,2,'success',0)
        self.failure(2)
        self.assertFalse(circuit.blocked(1,2))

    def test_attempt_deduplication(self):
        for _ in range(10):
            circuit.record(1,2,'same',0,AIError('rate_limited','fixed'))
        self.assertFalse(circuit.blocked(1,2))
        self.assertEqual(circuit.client().zcard(self.namespace+'1:2:window'),1)

    def test_local_invalid_output_and_unsent_errors_are_excluded(self):
        for code in ('concurrency_limit','invalid_response','invalid_agent_response','provider_error','task_cancelled'):
            for _ in range(4):
                circuit.record(1,2,uuid.uuid4().hex,0,AIError(code,'fixed'))
        self.failure(2)
        circuit.record(1,2,'unsent',0,AIError('network_unavailable','fixed',request_sent=False))
        self.assertFalse(circuit.blocked(1,2))

    def test_unknown_provider_failures_count_but_old_success_cannot_close(self):
        for _ in range(3):
            circuit.record(1,2,uuid.uuid4().hex,0,AIError('provider_timeout','fixed',unknown=True))
        circuit.record(1,2,'late',0)
        self.assertEqual(circuit.state(1,2),('OPEN',1))

    def test_window_expiry_does_not_carry_consecutive_failures(self):
        self.failure(2)
        key=self.namespace+'1:2:window'
        for row in circuit.client().zrange(key,0,-1):
            circuit.client().zadd(key,{row:0})
        self.failure(1)
        self.assertFalse(circuit.blocked(1,2))
        self.assertEqual(circuit.client().zcard(key),1)

    def test_cooldown_and_concurrent_probe_claim(self):
        self.failure()
        self.assertIsNone(circuit.claim(1,2))
        self.due()
        with ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(lambda _: circuit.claim(1,2),range(8)))
        leases=[item for item in results if item]
        self.assertEqual(len(leases),1)
        circuit.finish(1,2,leases[0],True)
        self.assertEqual(circuit.state(1,2),('CLOSED',3))

    def test_expired_probe_and_late_result_do_not_overwrite_new_owner(self):
        self.failure(); self.due()
        old=circuit.claim(1,2)
        circuit.client().delete(self.namespace+'1:2:probe')
        new=circuit.claim(1,2)
        circuit.finish(1,2,old,True)
        self.assertEqual(circuit.state(1,2)[0],'HALF_OPEN')
        circuit.finish(1,2,new,False)
        self.assertEqual(circuit.state(1,2)[0],'OPEN')

    def test_redis_outage_fails_open(self):
        with patch('ai.circuit.client',side_effect=OSError('private')):
            self.assertEqual(circuit.state(1,2),('CLOSED',0))
            self.assertIsNone(circuit.record(1,2,'x',0))


@skipUnless(os.environ.get('AI_REDIS_TEST_URL'), '需要显式真实 Redis 测试地址')
class RedisHealthTests(TestCase):
    def setUp(self):
        from ai.tests.test_module import ModuleTests
        ModuleTests.setUp(self)
        self.namespace='neopm:test:health:'+uuid.uuid4().hex+':'
        self.override=override_settings(AI_CIRCUIT_ENABLED=True, AI_CIRCUIT_KEY_PREFIX=self.namespace,
            AI_CIRCUIT_REDIS_URL=os.environ['AI_REDIS_TEST_URL'])
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(self.clean)

    def clean(self):
        keys=list(circuit.client().scan_iter(match=self.namespace+'*'))
        if keys: circuit.client().delete(*keys)

    def client_for(self, user):
        from ai.tests.test_module import ModuleTests
        return ModuleTests.client_for(self,user)

    def open(self):
        from ai.services import invoke
        with patch('ai.services.provider.complete',side_effect=AIError('provider_timeout','fixed',unknown=True)):
            for _ in range(3):
                with self.assertRaises(AIError):
                    invoke(self.configuration.pk,self.tenant.pk,self.user.pk,[])
        self.assertTrue(circuit.blocked(self.tenant.pk,self.configuration.pk))
        circuit.client().hset(f'{self.namespace}{self.tenant.pk}:{self.configuration.pk}:state','due',0)
        return circuit.claim(self.tenant.pk,self.configuration.pk)

    def test_probe_success_counts_and_restores_closed(self):
        from ai.tasks import check_model_health
        from ai.models import CallAttempt
        lease=self.open()
        with patch('ai.services.provider.complete',return_value=('OK',{})) as model:
            check_model_health(self.tenant.pk,self.configuration.pk,lease)
        self.assertEqual(circuit.state(self.tenant.pk,self.configuration.pk)[0],'CLOSED')
        attempt=CallAttempt.objects.get(purpose='health_check')
        self.assertEqual(attempt.owner_id,self.user.pk)
        self.configuration.refresh_from_db()
        self.assertEqual(self.configuration.calls_used,4)
        config=model.call_args.args[0]
        self.assertLessEqual(config.max_output_tokens,128)
        self.assertLessEqual(config.connect_timeout+config.response_timeout,15)

    def test_invalid_owner_skips_without_charge_or_recovery(self):
        from ai.tasks import check_model_health
        lease=self.open()
        self.user.is_active=False
        self.user.save()
        with patch('ai.services.provider.complete') as model:
            check_model_health(self.tenant.pk,self.configuration.pk,lease)
        model.assert_not_called()
        self.assertEqual(circuit.state(self.tenant.pk,self.configuration.pk)[0],'OPEN')
        self.configuration.refresh_from_db()
        self.assertEqual(self.configuration.calls_used,3)

    def test_failed_probe_reopens_without_fallback(self):
        from ai.tasks import check_model_health
        lease=self.open()
        with patch('ai.services.provider.complete',side_effect=AIError('provider_quota','fixed')) as model:
            check_model_health(self.tenant.pk,self.configuration.pk,lease)
        self.assertEqual(model.call_count,1)
        self.assertEqual(circuit.state(self.tenant.pk,self.configuration.pk)[0],'OPEN')

    def test_manual_test_recovers_only_when_holding_probe_lease(self):
        lease = self.open()
        circuit.finish(self.tenant.pk, self.configuration.pk, lease, False)
        circuit.client().hset(f'{self.namespace}{self.tenant.pk}:{self.configuration.pk}:state', 'due', 0)
        client = self.client_for(self.admin)
        with patch('ai.services.provider.complete', return_value=('OK', {})) as model:
            result = client.post(f'/api/ai/configurations/{self.configuration.pk}/test/')
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(circuit.state(self.tenant.pk,self.configuration.pk)[0], 'CLOSED')

    def test_scheduler_dispatches_only_one_probe(self):
        lease = self.open()
        circuit.finish(self.tenant.pk, self.configuration.pk, lease, False)
        member = f'{self.tenant.pk}:{self.configuration.pk}'
        circuit.client().hset(self.namespace+member+':state', 'due', 0)
        circuit.client().zadd(self.namespace+'due', {member: 0})
        with patch('ai.tasks.check_model_health.apply_async') as enqueue:
            circuit.schedule_checks()
            circuit.schedule_checks()
        self.assertEqual(enqueue.call_count, 1)
        self.assertEqual(circuit.state(self.tenant.pk,self.configuration.pk)[0], 'HALF_OPEN')

    def test_unknown_task_that_opens_circuit_is_never_compensated(self):
        from ai import services
        from ai.models import ModelConfiguration, DefaultAnalysisModel, CallAttempt
        backup = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='backup', model='backup',
            base_url=self.configuration.base_url, encrypted_api_key=self.configuration.encrypted_api_key,
            capabilities={'context_chars': 1000000})
        DefaultAnalysisModel.objects.create(tenant_id=self.tenant.pk, configuration=self.configuration, fallback_configuration=backup)
        error = AIError('provider_timeout', 'fixed', unknown=True)
        with patch('ai.services.enqueue'), patch('ai.services.provider.complete', side_effect=error) as model:
            for _ in range(2):
                with self.assertRaises(AIError):
                    services.invoke(self.configuration.pk, self.tenant.pk, self.user.pk, [])
            task = services.create_task(self.user, self.tenant.pk, {'scenario': 'project_summary',
                'text': '客户要求下周提交方案', 'idempotency_key': 'unknown-current'})[0]
            services.run_task(task.pk)
            services.run_task(task.pk)
        self.assertEqual(model.call_count, 3)
        self.assertTrue(circuit.blocked(self.tenant.pk,self.configuration.pk))
        self.assertFalse(CallAttempt.objects.filter(configuration=backup).exists())
        self.assertEqual(CallAttempt.objects.get(task=task).status, 'unknown')

    def test_new_task_routes_to_bound_backup_before_primary_call(self):
        from ai.models import ModelConfiguration, DefaultAnalysisModel, CallAttempt
        from ai.tests.test_module import summary
        from ai import services
        self.open()
        backup=ModelConfiguration.objects.create(tenant_id=self.tenant.pk,name='backup',model='backup',
            base_url=self.configuration.base_url,encrypted_api_key=self.configuration.encrypted_api_key,
            capabilities={'context_chars':1000000})
        DefaultAnalysisModel.objects.create(tenant_id=self.tenant.pk,configuration=self.configuration,fallback_configuration=backup)
        with patch('ai.services.enqueue'):
            task=services.create_task(self.user,self.tenant.pk,{'scenario':'project_summary','text':'客户要求下周提交方案','idempotency_key':'open-route'})[0]
            with patch('ai.services.provider.complete',return_value=(summary(),{})) as model:
                services.run_task(task.pk)
                services.run_task(task.pk)
        self.assertEqual(model.call_count,1)
        task.refresh_from_db()
        self.assertEqual(task.execution_state['reason'],'circuit_open')
        self.assertEqual(CallAttempt.objects.get(task=task).configuration_id,backup.pk)
