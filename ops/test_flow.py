"""业务阶段、解析失败定位、流程关联及多系统日志身份的回归。"""
import json
import logging
import uuid
from unittest.mock import patch
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from accounts.models import Tenant, User
from ai.models import ModelConfiguration, AnalysisTask
from ai.security import encrypt
from ops.events import emit, log_context
from ops.logging import SafeJsonFormatter
from ops.models import RuntimeLog
from ops.tests import indexed_events
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken


class FlowTests(TestCase):
    def setUp(self):
        self.a = Tenant.objects.create(name='流程甲')
        self.b = Tenant.objects.create(name='流程乙')
        self.user = User.objects.create_user(username='flow', tenant=self.a, is_superuser=True)
        self.config = ModelConfiguration.objects.create(tenant_id=self.a.pk, name='测试模型', base_url='https://models.example.com', model='test', encrypted_api_key=encrypt('test-key'))
        self.client = APIClient(); self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(self.user)))

    def record(self, code, tenant=None, **values):
        with indexed_events(), log_context(tenant_id=tenant or self.a.pk, source='worker'):
            emit(code, **values)
        return RuntimeLog.objects.filter(event_code=code).latest('created_at')

    def test_business_category_removes_http_and_framework_noise(self):
        self.record('task.started', scenario='contract_extract')
        self.record('http.completed')
        self.record('framework.event')
        result = self.client.get('/api/ops/logs/?category=business').data['data']
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['items'][0]['step_label'], '开始分析')
        self.assertIn('合同信息提取', result['items'][0]['description'])

    def test_problem_filter_includes_warnings_and_errors_across_categories(self):
        self.record('task.started')
        self.record('file.parse_failed', level='ERROR', error_code='invalid_file')
        self.record('http.completed', level='WARNING', http_status=400)
        result = self.client.get('/api/ops/logs/?problems=true').data['data']
        self.assertEqual(result['total'], 2)
        self.assertEqual(result['counts'], {'ERROR': 1, 'WARNING': 1})

    def test_real_upload_and_eager_task_produce_a_complete_business_flow(self):
        content = json.dumps({'fields': {'amount': {'raw': '100万元', 'quote': '合同金额100万元', 'source_id': 'upload:1:text'},
            'payment_terms': {'raw': '签约后付30%', 'quote': '签订合同后支付30%', 'source_id': 'upload:1:text'}}})
        file = SimpleUploadedFile('流程合同.txt', '合同金额100万元，签订合同后支付30%'.encode(), content_type='text/plain')
        with indexed_events(), patch('ai.services.provider.complete', return_value=(content, {'input_tokens': 2, 'output_tokens': 3})):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post('/api/ai/tasks/', {'scenario': 'contract_extract', 'configuration_id': self.config.pk, 'idempotency_key': 'flow', 'files': file}, format='multipart')
        self.assertEqual(response.status_code, 202)
        task = AnalysisTask.objects.get()
        self.assertEqual(task.status, 'succeeded')
        result = self.client.get('/api/ops/logs/', {'task_id': str(task.pk), 'include_preparation': True, 'category': 'business', 'order': 'asc', 'page_size': 100}).data['data']
        codes = [item['event_code'] for item in result['items']]
        for code in ['analysis.started', 'file.parse_started', 'file.parse_completed', 'task.created', 'task.permissions', 'task.permissions_checked', 'task.prompt_ready', 'model.started', 'model.succeeded', 'task.validation', 'task.validated', 'task.finished']:
            self.assertIn(code, codes)
        self.assertLess(codes.index('file.parse_started'), codes.index('file.parse_completed'))
        self.assertLess(codes.index('file.parse_completed'), codes.index('task.created'))
        validation = next(item for item in result['items'] if item['event_code'] == 'task.validated')
        self.assertIn('1 项待确认', validation['description'])
        self.assertEqual(validation['level'], 'INFO')

    def test_invalid_file_has_filename_step_and_fixed_error_reason(self):
        file = SimpleUploadedFile('损坏合同.pdf', b'private-not-a-pdf', content_type='application/pdf')
        with indexed_events():
            response = self.client.post('/api/ai/tasks/', {'scenario': 'contract_extract', 'configuration_id': self.config.pk, 'idempotency_key': 'bad-file', 'files': file}, format='multipart')
        self.assertGreaterEqual(response.status_code, 400)
        record = RuntimeLog.objects.get(event_code='file.parse_failed')
        self.assertIn('损坏合同.pdf', record.message)
        self.assertEqual(record.metadata['step'], 'file_parse')
        self.assertNotIn('private-not-a-pdf', record.search_text)

    def test_preparation_association_is_tenant_and_task_scoped(self):
        task_id, request_id = str(uuid.uuid4()), str(uuid.uuid4())
        self.record('task.created', task_id=task_id, request_id=request_id)
        self.record('file.parse_started', request_id=request_id)
        self.record('file.parse_started', tenant=self.b.pk, request_id=request_id)
        self.record('task.started', task_id=str(uuid.uuid4()), request_id=request_id)
        result = self.client.get('/api/ops/logs/', {'scope':'all', 'task_id':task_id, 'include_preparation':True}).data['data']
        self.assertEqual(result['total'], 2)
        self.assertTrue(all(item['tenant_id'] == self.a.pk for item in result['items']))

    def test_ascending_order_and_invalid_new_filters(self):
        first = self.record('task.started')
        last = self.record('task.finished')
        items = self.client.get('/api/ops/logs/?order=asc').data['data']['items']
        self.assertEqual(str(items[0]['id']), str(first.pk))
        self.assertEqual(str(items[-1]['id']), str(last.pk))
        for query in ['category=unknown', 'order=sideways', 'problems=unsafe', 'include_preparation=invalid']:
            self.assertEqual(self.client.get('/api/ops/logs/?' + query).status_code, 400)

    @override_settings(OPS_SYSTEM_NAME='neopm-ai', OPS_SERVICE_NAME='ai-worker', OPS_ENVIRONMENT='production', OPS_INSTANCE_ID='worker-1')
    def test_json_console_is_self_describing_and_cannot_spoof_service_identity(self):
        with indexed_events(), log_context(tenant_id=self.a.pk, source='worker'):
            emit('task.started', scenario='contract_extract', system='spoofed', service='spoofed')
        row = RuntimeLog.objects.get(event_code='task.started')
        self.assertEqual(row.metadata['system'], 'neopm-ai')
        self.assertEqual(row.metadata['service'], 'ai-worker')
        record = logging.LogRecord('neopm.runtime', logging.INFO, __file__, 1, 'raw-secret', (), None)
        record.ops_event = 'task.started'; record.ops_context = {'source': 'worker'}; record.ops_metadata = {'scenario': 'contract_extract'}
        payload = json.loads(SafeJsonFormatter().format(record))
        self.assertEqual(payload['schema_version'], 1)
        self.assertEqual(payload['service'], 'ai-worker')
        self.assertEqual(payload['category'], 'business')
        self.assertNotIn('raw-secret', json.dumps(payload))

    def test_filename_discards_paths_and_tokens(self):
        row = self.record('file.parse_started', file_name=r'C:\private\sk-1234567890-secret.txt')
        self.assertNotIn('private', row.message)
        self.assertNotIn('sk-1234567890-secret', row.message)

    def test_failure_result_names_the_failed_step_even_in_errors_only_view(self):
        row = self.record('task.finished', level='ERROR', scenario='contract_extract', status='failed', error_code='invalid_output', failed_step='validate')
        self.assertIn('整理分析结果', row.message)
        result = self.client.get('/api/ops/logs/?problems=true').data['data']['items'][0]
        self.assertEqual(result['step_label'], '整理分析结果')
        self.assertIn('模型返回格式', result['description'])
