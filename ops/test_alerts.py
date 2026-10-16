"""告警来源、租户、触发、恢复及接口的独立服务回归。"""
import json
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Tenant, User
from ai.models import AnalysisTask, ModelConfiguration
from ops.alert_models import AlertRule, MonitorAlert
from ops.alerting import scan_rule, scan_rules
from ops.models import RuntimeLog


SYSTEMS = [{'id': 'neopm-ai', 'name': 'AI', 'loki_tenant': 'ai-space', 'tenant_mode': 'ai'},
           {'id': 'our', 'name': 'Our', 'loki_tenant': 'our-space', 'tenant_mode': 'independent'}]


class AlertTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.tenant = Tenant.objects.create(name='A')
        self.other_tenant = Tenant.objects.create(name='B')
        self.admin = User.objects.create_superuser(username='admin', tenant=self.tenant)
        self.viewer = User.objects.create_user(username='viewer', tenant=self.tenant)
        self.viewer.user_permissions.add(Permission.objects.get(codename='view_runtimelog'))
        self.normal = User.objects.create_user(username='normal', tenant=self.tenant)
        self.client = self.client_for(self.admin)
        self.rule = AlertRule.objects.create(system_id='neopm-ai', tenant_id=self.tenant.pk,
            scope_key=f'neopm-ai:{self.tenant.pk}', name='任务失败', kind='critical_failure',
            event_codes=['task.failed', 'task.succeeded'], enabled_since=self.now - timedelta(hours=2),
            created_by=self.admin.pk, updated_by=self.admin.pk)

    def client_for(self, user):
        client = APIClient(); client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(user)))
        return client

    def event(self, code='task.failed', level='ERROR', seconds=10, tenant=None, **kwargs):
        return RuntimeLog.objects.create(tenant_id=tenant or self.tenant.pk, level=level, source='worker',
            event_code=code, message='不可公开的业务正文', process_id=1, component='test',
            created_at=self.now - timedelta(seconds=seconds), **kwargs)

    def scan(self, now=None):
        self.rule.save()
        result = scan_rule(self.rule.pk, now or self.now)
        self.rule.refresh_from_db()
        return result

    def test_failure_dedup_acknowledgement_recovery_and_recurrence(self):
        self.event(task_id=uuid.uuid4())
        self.assertEqual(self.scan()['created'], 1)
        self.assertEqual(self.scan()['created'], 0)
        alert = MonitorAlert.objects.get()
        response = self.client.post(f'/api/ops/alerts/{alert.pk}/acknowledge/')
        self.assertEqual(response.status_code, 200)
        alert.refresh_from_db(); stamp = alert.acknowledged_at
        self.client.post(f'/api/ops/alerts/{alert.pk}/acknowledge/')
        alert.refresh_from_db(); self.assertEqual(alert.acknowledged_at, stamp)
        self.assertEqual(alert.state, 'firing')
        self.event('task.succeeded', 'INFO', seconds=0)
        self.assertEqual(self.scan()['recovered'], 1)
        self.event(seconds=-10)
        self.assertEqual(self.scan(self.now + timedelta(seconds=20))['created'], 1)
        self.assertEqual(MonitorAlert.objects.count(), 2)

    def test_silence_does_not_recover_failure_and_steps_do_not_interrupt_streak(self):
        self.rule.kind = 'consecutive_failure'; self.rule.threshold = 3
        self.rule.event_codes = []
        self.event(seconds=50); self.event('task.started', 'INFO', seconds=45)
        self.event(seconds=40); self.event(seconds=30)
        self.assertEqual(self.scan()['created'], 1)
        self.assertEqual(self.scan(self.now + timedelta(hours=4))['recovered'], 0)
        self.assertEqual(MonitorAlert.objects.get().state, 'firing')

    def test_window_success_and_foreign_tenant(self):
        self.rule.kind = 'consecutive_failure'
        self.event(seconds=4000); self.event(seconds=50); self.event(seconds=40)
        self.event(tenant=self.other_tenant.pk, seconds=30)
        self.assertEqual(self.scan()['created'], 0)
        self.event('task.succeeded', 'INFO', seconds=20)
        self.event(seconds=10)
        self.assertEqual(self.scan()['created'], 0)

    def test_timeout_uses_real_independent_ai_tasks(self):
        configuration = ModelConfiguration.objects.create(tenant_id=self.tenant.pk, name='c',
            base_url='https://models.example.com', model='example')
        task = AnalysisTask.objects.create(tenant_id=self.tenant.pk, owner_id=self.admin.pk, scenario='contract_extract',
            configuration=configuration, idempotency_key='timeout-case', input_hash='x', status='running',
            started_at=self.now - timedelta(minutes=12))
        self.rule.kind = 'timeout'; self.rule.event_codes = []
        self.assertEqual(self.scan()['created'], 1)
        self.assertEqual(MonitorAlert.objects.get().evidence['task_id'], str(task.pk))
        task.status = 'succeeded'; task.save()
        self.assertEqual(self.scan()['recovered'], 1)

    def test_missed_requires_agreed_success_signal_and_grace(self):
        self.rule.kind = 'missed'; self.rule.interval_seconds = 600; self.rule.grace_seconds = 60
        self.rule.enabled_since = self.now - timedelta(seconds=650)
        self.rule.event_codes = ['push.completed']
        self.assertEqual(self.scan()['created'], 0)
        self.assertEqual(self.scan(self.now + timedelta(seconds=20))['created'], 1)
        self.event('task.succeeded', 'INFO', seconds=-25)
        self.assertEqual(self.scan(self.now + timedelta(seconds=30))['recovered'], 0)
        self.event('push.completed', 'INFO', seconds=-35)
        self.assertEqual(self.scan(self.now + timedelta(seconds=40))['recovered'], 1)

    def test_disabling_preserves_history_without_reporting_recovery(self):
        self.event(); self.scan()
        response = self.client.patch(f'/api/ops/alert-rules/{self.rule.pk}/', {'is_enabled': False}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(MonitorAlert.objects.get().state, 'disabled')

    def test_readers_cannot_manage_and_normal_users_cannot_read(self):
        path = '/api/ops/alert-rules/'
        self.assertEqual(APIClient().get(path).status_code, 401)
        self.assertEqual(self.client_for(self.normal).get(path).status_code, 403)
        client = self.client_for(self.viewer)
        self.assertEqual(client.get(path).status_code, 200)
        self.assertEqual(client.post(path, {}, format='json').status_code, 403)
        self.assertEqual(client.post('/api/ops/monitoring/check/').status_code, 403)

    def test_cross_tenant_lists_mutations_and_acknowledgements_are_scoped(self):
        self.event(); self.scan(); alert = MonitorAlert.objects.get()
        headers = {'HTTP_TENANT_ID': str(self.other_tenant.pk)}
        self.assertEqual(self.client.get('/api/ops/alerts/', **headers).data['data']['total'], 0)
        self.assertEqual(self.client.patch(f'/api/ops/alert-rules/{self.rule.pk}/', {'is_enabled': False}, **headers).status_code, 404)
        self.assertEqual(self.client.post(f'/api/ops/alerts/{alert.pk}/acknowledge/', **headers).status_code, 404)
        self.assertEqual(self.client_for(self.viewer).get('/api/ops/alerts/', **headers).status_code, 403)

    def test_filters_validation_and_no_business_bodies_in_alerts(self):
        self.event(); self.scan()
        response = self.client.get('/api/ops/alerts/?state=firing&kind=critical_failure&acknowledged=false')
        self.assertEqual(response.data['data']['total'], 1)
        self.assertNotIn('不可公开的业务正文', json.dumps(response.data, ensure_ascii=False))
        for query in ('page=0', 'page_size=101', 'state=bad', 'kind=bad'):
            self.assertEqual(self.client.get('/api/ops/alerts/?' + query).status_code, 400)
        for changes in ({'threshold': 0}, {'timeout_seconds': 0}, {'service': 'x"| json'},
                        {'event_codes': ['x" | json']}, {'kind': 'missed', 'event_codes': ['task.started']}):
            self.assertEqual(self.client.patch(f'/api/ops/alert-rules/{self.rule.pk}/', changes, format='json').status_code, 400)

    @override_settings(OPS_LOG_SYSTEMS=SYSTEMS)
    def test_independent_system_does_not_map_ai_tenant_and_denies_task_timeout(self):
        body = {'name': 'Our 推送', 'kind': 'missed', 'event_codes': ['push.completed']}
        response = self.client.post('/api/ops/alert-rules/?system=our', body, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data['data']['tenant_id'])
        other = self.client.get('/api/ops/alert-rules/?system=our', HTTP_TENANT_ID=str(self.other_tenant.pk))
        self.assertEqual(len(other.data['data']['items']), 1)
        self.assertEqual(self.client.post('/api/ops/alert-rules/?system=our', {'name': 'timeout', 'kind': 'timeout'}, format='json').status_code, 400)
        self.assertEqual(self.client_for(self.viewer).get('/api/ops/alerts/?system=our').status_code, 403)

    @override_settings(OPS_LOG_SYSTEMS=SYSTEMS)
    def test_upstream_outage_preserves_firing_alert_and_records_error(self):
        self.rule.system_id = 'our'; self.rule.tenant_id = None; self.rule.scope_key = 'our:system'; self.rule.save()
        active = MonitorAlert.objects.create(rule=self.rule, title='Our 异常', severity='critical')
        with patch('ops.alerting.fetch_loki', side_effect=RuntimeError('private upstream details')):
            result = scan_rules()
        self.assertEqual(result['errors'], 1)
        active.refresh_from_db(); self.assertEqual(active.state, 'firing')
        self.rule.refresh_from_db(); self.assertNotIn('private', self.rule.last_error)
        self.assertTrue(self.rule.last_error)

    @override_settings(OPS_LOG_SYSTEMS=SYSTEMS)
    def test_loki_system_tenant_and_event_filters_are_rechecked(self):
        def stream(system, tenant, code, stamp):
            return {'stream': {'system': system, 'service_name': 'ai-worker'}, 'values': [[str(stamp), json.dumps({
                'tenant_id': tenant, 'event_code': code, 'level': 'ERROR'})]]}
        stamp = int((self.now - timedelta(seconds=1)).timestamp() * 1000000) * 1000
        streams = [stream('our', self.tenant.pk, 'task.failed', stamp),
                   stream('neopm-ai', self.other_tenant.pk, 'task.failed', stamp),
                   stream('neopm-ai', self.tenant.pk, 'unrelated.failed', stamp)]
        with patch('ops.alerting.fetch_loki', return_value=streams) as fetch:
            self.assertEqual(self.scan()['created'], 0)
        self.assertEqual(fetch.call_args.args[1], 'ai-space')
        self.assertIn('tenant_id=', fetch.call_args.args[0]['query'])
        streams.append(stream('neopm-ai', self.tenant.pk, 'task.failed', stamp))
        with patch('ops.alerting.fetch_loki', return_value=streams):
            self.assertEqual(self.scan()['created'], 1)

    def test_rule_changes_start_new_monitoring_period(self):
        self.event(); self.scan()
        response = self.client.patch(f'/api/ops/alert-rules/{self.rule.pk}/', {'name': '新名称'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(MonitorAlert.objects.get().state, 'disabled')
        self.rule.refresh_from_db()
        self.assertEqual(self.scan()['created'], 0)

    def test_historical_alert_kind_is_preserved_after_rule_type_changes(self):
        self.event(); self.scan()
        result = self.client.patch(f'/api/ops/alert-rules/{self.rule.pk}/',
            {'kind': 'consecutive_failure'}, format='json')
        self.assertEqual(result.status_code, 200)
        result = self.client.get('/api/ops/alerts/?kind=critical_failure')
        self.assertEqual(result.data['data']['total'], 1)
        self.assertEqual(result.data['data']['items'][0]['kind'], 'critical_failure')

    def test_disabled_ai_tenant_does_not_create_or_recover_alerts(self):
        self.event(); self.scan()
        self.tenant.is_active = False; self.tenant.save()
        self.assertEqual(self.scan()['recovered'], 0)
        self.assertEqual(MonitorAlert.objects.get().state, 'disabled')

    def test_summary_and_manual_check_use_current_scope(self):
        response = self.client.post('/api/ops/monitoring/check/')
        self.assertEqual(response.status_code, 200)
        response = self.client.get('/api/ops/monitoring/')
        self.assertEqual(response.data['data']['enabled_rules'], 1)
        self.assertIsNotNone(response.data['data']['checks'][0]['last_successful_check_at'])

    def test_disabled_rule_history_and_invalid_scanner_interval(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command('ops_scan_alerts', interval=1)
