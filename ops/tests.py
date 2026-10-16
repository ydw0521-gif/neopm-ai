"""运维授权、全量搜索、追踪、脱敏及日志失败隔离的回归测试。"""
from contextlib import contextmanager, redirect_stderr
from datetime import timedelta
import io
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import uuid
from django.contrib.auth.models import Permission
from django.conf import settings
from django.core.management import call_command
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken
from accounts.models import Tenant, User
from ai.models import AnalysisTask, ModelConfiguration
from ai.scenarios import CONTRACT_FIELDS
from ai.security import encrypt
from ops.events import CONTEXT, emit, log_context
from ops.logging import DatabaseLogHandler, ProcessFileHandler, SafeJsonFormatter, payload_for
from ops.models import RuntimeLog


@contextmanager
def indexed_events():
    logger = logging.getLogger('neopm.runtime')
    previous = (logger.handlers[:], logger.level, logger.propagate, logger.disabled)
    handler = DatabaseLogHandler()
    logger.handlers = [handler]; logger.setLevel(logging.INFO); logger.propagate = False; logger.disabled = False
    try:
        yield
    finally:
        logger.handlers, logger.level, logger.propagate, logger.disabled = previous
        handler.close()


class OperationsTests(TestCase):
    def setUp(self):
        self.a = Tenant.objects.create(name='租户甲')
        self.b = Tenant.objects.create(name='租户乙')
        self.admin = User.objects.create_superuser(username='admin', password='test-pass', tenant=self.a)
        self.user = User.objects.create_user(username='normal', tenant=self.a)
        self.operator = User.objects.create_user(username='operator', tenant=self.a)
        self.viewer = User.objects.create_user(username='viewer', tenant=self.a)
        view = Permission.objects.get(content_type__app_label='ops', codename='view_runtimelog')
        switch = Permission.objects.get(content_type__app_label='ops', codename='cross_tenant_access')
        self.operator.user_permissions.add(view, switch)
        self.viewer.user_permissions.add(view)
        self.request_id, self.task_id = uuid.uuid4(), uuid.uuid4()
        self.log_a = self.make_log(self.a.pk, 'ERROR', 'output_truncated', request_id=self.request_id, task_id=self.task_id)
        self.make_log(self.a.pk, 'INFO', 'task.started')
        self.log_b = self.make_log(self.b.pk, 'WARNING', 'foreign_tenant_event')
        self.make_log(None, 'INFO', 'worker.ready')
        self.make_log(self.a.pk, 'INFO', 'expired', created_at=timezone.now()-timedelta(days=40))

    def make_log(self, tenant, level, event, **extra):
        return RuntimeLog.objects.create(tenant_id=tenant, level=level, source='model', event_code=event,
            message='测试日志', process_id=1, component='test', search_text=event, **extra)

    def client_for(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(user)))
        return client

    def test_anonymous_and_normal_users_cannot_read_logs(self):
        self.assertEqual(APIClient().get('/api/ops/logs/').status_code, 401)
        self.assertEqual(self.client_for(self.user).get('/api/ops/logs/').status_code, 403)
        self.assertEqual(self.client_for(self.user).get('/api/ops/tenants/').status_code, 403)

    def test_local_viewer_cannot_escalate_scope_or_fetch_foreign_detail(self):
        client = self.client_for(self.viewer)
        self.assertEqual(client.get('/api/ops/logs/').data['data']['total'], 2)
        self.assertEqual(client.get('/api/ops/logs/', {'scope':'all'}).status_code, 403)
        self.assertEqual(client.get('/api/ops/logs/', {'tenant_id':self.b.pk}).status_code, 403)
        self.assertEqual(client.get('/api/ops/logs/%s/' % self.log_b.pk).status_code, 404)

    def test_operator_can_switch_tenant_and_global_log_scope(self):
        client = self.client_for(self.operator)
        response = client.get('/api/ops/logs/', HTTP_TENANT_ID=str(self.b.pk))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['total'], 1)
        self.assertEqual(response.data['data']['items'][0]['tenant_id'], self.b.pk)
        self.assertEqual(client.get('/api/ops/logs/', {'scope':'all'}).data['data']['total'], 4)
        self.assertEqual(client.get('/api/ops/logs/', {'scope':'system'}).data['data']['total'], 1)

    def test_whole_range_keyword_search_finds_records_outside_first_page(self):
        for _ in range(55):
            self.make_log(self.a.pk, 'INFO', 'newer-no-match')
        result = self.client_for(self.operator).get('/api/ops/logs/', {'q':'output_truncated', 'page_size':20}).data['data']
        self.assertEqual(result['total'], 1)
        self.assertEqual(str(result['items'][0]['id']), str(self.log_a.pk))

    def test_level_time_and_uuid_filters_apply_before_pagination(self):
        result = self.client_for(self.operator).get('/api/ops/logs/', {'level':'ERROR', 'request_id':str(self.request_id), 'task_id':str(self.task_id)}).data['data']
        self.assertEqual(result['counts'], {'ERROR':1})
        self.assertEqual(result['total'], 1)

    def test_invalid_query_and_long_time_range_are_rejected(self):
        client = self.client_for(self.operator)
        for query in ({'request_id':'not-uuid'}, {'level':'TRACE'}, {'page_size':100000}, {'q':'x'*201},
                      {'date_from':(timezone.now()-timedelta(days=32)).isoformat()}):
            self.assertEqual(client.get('/api/ops/logs/', query).status_code, 400)

    def test_global_tenant_switch_is_authorized_for_other_ai_pages(self):
        client = self.client_for(self.operator)
        response = client.get('/api/auth/me/', HTTP_TENANT_ID=str(self.b.pk))
        self.assertEqual(response.data['tenant_name'], self.b.name)
        self.assertTrue(response.data['can_switch_tenant'])
        self.assertEqual(self.client_for(self.user).get('/api/ai/', HTTP_TENANT_ID=str(self.b.pk)).status_code, 403)
        self.assertEqual(client.get('/api/ai/', HTTP_TENANT_ID=str(self.b.pk)).status_code, 200)

    def test_log_role_does_not_automatically_grant_model_management(self):
        self.assertEqual(self.client_for(self.operator).get('/api/ai/configurations/', HTTP_TENANT_ID=str(self.b.pk)).status_code, 403)

    def test_model_management_queries_use_selected_tenant(self):
        permission = Permission.objects.get(content_type__app_label='ai', codename='manage_ai')
        self.operator.user_permissions.add(permission)
        a = ModelConfiguration.objects.create(tenant_id=self.a.pk, name='甲模型', base_url='https://models.example.com', model='a')
        b = ModelConfiguration.objects.create(tenant_id=self.b.pk, name='乙模型', base_url='https://models.example.com', model='b')
        result = self.client_for(self.operator).get('/api/ai/configurations/', HTTP_TENANT_ID=str(self.b.pk)).data['data']
        self.assertEqual([item['id'] for item in result], [b.pk])

    def test_locked_operator_cannot_switch_tenant_or_read_logs(self):
        self.operator.is_locked = True; self.operator.save()
        self.assertEqual(self.client_for(self.operator).get('/api/ops/logs/').status_code, 403)

    def test_ops_query_does_not_log_itself(self):
        before = RuntimeLog.objects.count()
        with indexed_events():
            self.client_for(self.operator).get('/api/ops/logs/', {'q':'sensitive-search-not-saved'})
        self.assertEqual(RuntimeLog.objects.count(), before)

    def test_http_event_has_server_generated_request_id_without_query_or_body(self):
        with indexed_events():
            response = self.client_for(self.operator).get('/api/ai/?api_key=do-not-log-this')
        record = RuntimeLog.objects.filter(event_code='http.completed').get()
        self.assertEqual(str(record.request_id), response['X-Request-ID'])
        self.assertEqual(record.tenant_id, self.a.pk)
        self.assertNotIn('do-not-log-this', record.search_text)

    def test_structured_payload_drops_secrets_and_exception_messages(self):
        try:
            raise ValueError('password=never-log-plaintext-contract')
        except ValueError as error:
            with indexed_events(), log_context(request_id=str(self.request_id), tenant_id=self.a.pk):
                emit('api.unhandled', level='ERROR', exc=error, api_key='never-log-key', text='private-contract', duration_ms=8)
        record = RuntimeLog.objects.get(event_code='api.unhandled')
        encoded = json.dumps({'metadata':record.metadata,'stack':record.stack,'search':record.search_text})
        for secret in ['never-log-plaintext-contract','never-log-key','private-contract']:
            self.assertNotIn(secret, encoded)
        self.assertEqual(record.metadata['exception_type'], 'ValueError')
        self.assertTrue(record.stack)

    def test_raw_framework_messages_and_arguments_are_not_saved(self):
        record = logging.LogRecord('django.server', logging.ERROR, __file__, 1,
                                  'Authorization: Bearer secret-token %s', ('private-body',), None)
        serialized = SafeJsonFormatter().format(record)
        self.assertNotIn('secret-token', serialized)
        self.assertNotIn('private-body', serialized)

    def test_index_failure_does_not_break_business_transaction(self):
        captured = io.StringIO()
        with indexed_events(), redirect_stderr(captured), patch('ops.models.RuntimeLog.objects.create', side_effect=DatabaseError('secret-connection-string')):
            emit('task.started', tenant_id=self.a.pk)
        Tenant.objects.create(name='业务事务仍可写入')
        self.assertNotIn('secret-connection-string', captured.getvalue())

    def test_context_is_reset_between_requests_and_tenants(self):
        original = dict(CONTEXT.get())
        with log_context(tenant_id=self.a.pk):
            with log_context(tenant_id=self.b.pk):
                self.assertEqual(CONTEXT.get()['tenant_id'], self.b.pk)
            self.assertEqual(CONTEXT.get()['tenant_id'], self.a.pk)
        self.assertEqual(CONTEXT.get(), original)

    def test_file_sink_rotates_without_raw_text(self):
        test_root = Path(settings.BASE_DIR) / '.local' / 'test-log-files'
        test_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=test_root) as directory, override_settings(OPS_LOG_DIR=directory, OPS_LOG_MAX_BYTES=500, OPS_LOG_BACKUPS=2):
            handler = ProcessFileHandler(); handler.setFormatter(SafeJsonFormatter())
            for _ in range(8):
                record = logging.LogRecord('test', logging.INFO, __file__, 1, 'private-body', (), None)
                handler.handle(record)
            handler.close()
            files = list(Path(directory).glob('runtime-*'))
            self.assertGreater(len(files), 1)
            for path in files:
                self.assertNotIn('private-body', path.read_text(encoding='utf-8'))

    def test_worker_trace_preserves_request_id_and_selected_tenant(self):
        configuration = ModelConfiguration.objects.create(tenant_id=self.b.pk, name='测试', base_url='https://models.example.com/v1', model='test', encrypted_api_key=encrypt('test-key'))
        fields = {field:None for field in CONTRACT_FIELDS}
        fields['amount'] = {'raw':'100万元','quote':'合同金额100万元','source_id':'text:1','alternatives':[]}
        content = json.dumps({'fields':fields,'warnings':[]})
        with indexed_events(), patch('ai.services.provider.complete', return_value=(content, {'input_tokens':10,'output_tokens':20})):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client_for(self.operator).post('/api/ai/tasks/', {'scenario':'contract_extract','configuration_id':configuration.pk,'text':'合同金额100万元','idempotency_key':'trace'}, format='json', HTTP_TENANT_ID=str(self.b.pk))
        self.assertEqual(response.status_code, 202)
        task = AnalysisTask.objects.get()
        self.assertEqual(task.tenant_id, self.b.pk)
        self.assertEqual(task.status, 'succeeded')
        self.assertTrue(RuntimeLog.objects.filter(event_code='worker.received', tenant_id=self.b.pk, task_id=task.pk, request_id=response['X-Request-ID']).exists())
        # 新版按运维需求保留脱敏请求正文，可用合同关键词搜索诊断记录。
        self.assertIn('合同金额100万元', ' '.join(RuntimeLog.objects.values_list('search_text', flat=True)))

    def test_log_cleanup_removes_only_expired_index_and_matching_files(self):
        test_root = Path(settings.BASE_DIR) / '.local' / 'test-log-files'
        test_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=test_root) as directory:
            old = Path(directory) / 'runtime-999.jsonl.1'
            recent = Path(directory) / 'runtime-999.jsonl'
            unrelated = Path(directory) / 'keep.txt'
            for path in (old, recent, unrelated):
                path.write_text('test', encoding='utf-8')
            expired = (timezone.now()-timedelta(days=40)).timestamp()
            os.utime(old, (expired, expired))
            os.utime(unrelated, (expired, expired))
            with override_settings(OPS_LOG_DIR=directory, OPS_LOG_RETENTION_DAYS=14):
                call_command('ops_cleanup_logs', stdout=io.StringIO())
            self.assertFalse(old.exists())
            self.assertTrue(recent.exists())
            self.assertTrue(unrelated.exists())
            self.assertFalse(RuntimeLog.objects.filter(event_code='expired').exists())

    def test_management_command_grants_explicit_operations_role(self):
        call_command('grant_ops', self.user.username, stdout=io.StringIO())
        response = self.client_for(self.user).get('/api/ops/logs/', HTTP_TENANT_ID=str(self.b.pk))
        self.assertEqual(response.status_code, 200)

    def test_log_database_failure_returns_safe_json_without_debug_body(self):
        with patch('ops.views.RuntimeLog.objects.filter', side_effect=DatabaseError('secret-db-password')):
            response = self.client_for(self.operator).get('/api/ops/logs/')
        self.assertEqual(response.status_code, 500)
        self.assertNotIn('secret-db-password', response.content.decode())
