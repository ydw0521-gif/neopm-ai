"""多系统边界、固定 Loki 空间、限长和不可用提示的回归。"""
import json
import uuid
from unittest.mock import patch
from django.contrib.auth.models import Permission
from django.test import TestCase, SimpleTestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken
from accounts.models import Tenant, User
from ops.central import fetch_loki
from ops.models import RuntimeLog

SYSTEMS = [{'id': 'neopm-ai', 'name': 'AI 系统', 'loki_tenant': 'neopm-ai', 'tenant_mode': 'ai'},
           {'id': 'our', 'name': 'Our 业务系统', 'loki_tenant': 'our'}]


@override_settings(OPS_LOG_SYSTEMS=SYSTEMS, OPS_LOKI_URL='http://loki:3100')
class CentralLogTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name='运维测试租户')
        self.admin = User.objects.create_user(username='central-admin', tenant=self.tenant, is_superuser=True)
        self.viewer = User.objects.create_user(username='local-viewer', tenant=self.tenant)
        self.viewer.user_permissions.add(Permission.objects.get(codename='view_runtimelog', content_type__app_label='ops'))
        self.client = APIClient()
        self.login(self.admin)

    def login(self, user):
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(user)))

    def stream(self, system='our', **payload):
        return {'stream': {'system': system, 'service_name': system + '-app'},
            'values': [['1792108800000000000', json.dumps({'message': '数据库连接检查通过', 'level': 'INFO',
                'category': 'business', 'step_label': '检查数据库', **payload})]]}

    def test_system_list_and_external_access_require_cross_system_authorization(self):
        result = self.client.get('/api/ops/log-systems/').data['data']['items']
        self.assertEqual([item['id'] for item in result], ['neopm-ai', 'our'])
        self.assertTrue(all('loki_tenant' not in item for item in result))
        self.login(self.viewer)
        result = self.client.get('/api/ops/log-systems/').data['data']['items']
        self.assertEqual(result, [{'id': 'neopm-ai', 'name': 'AI 系统', 'backend': 'local', 'tenant_mode': 'ai'}])
        with patch('ops.central.fetch_loki') as fetch:
            self.assertEqual(self.client.get('/api/ops/central-logs/?system=our').status_code, 403)
            fetch.assert_not_called()

    def test_no_view_permission_cannot_list_systems_or_read_external_logs(self):
        user = User.objects.create_user(username='ordinary', tenant=self.tenant)
        self.login(user)
        for path in ['log-systems/', 'central-logs/?system=our']:
            self.assertEqual(self.client.get('/api/ops/' + path).status_code, 403)

    @patch('ops.central.fetch_loki')
    def test_our_space_is_fixed_and_foreign_streams_are_discarded_without_database_import(self, fetch):
        fetch.return_value = [self.stream(), self.stream('neopm-ai', message='AI-only-marker')]
        before = RuntimeLog.objects.count()
        response = self.client.get('/api/ops/central-logs/', {'system': 'our', 'scope': 'all', 'tenant_id': 123, 'loki_tenant': 'neopm-ai', 'url': 'http://attacker'})
        self.assertEqual(response.status_code, 200)
        params, space = fetch.call_args.args
        self.assertEqual(space, 'our')
        self.assertEqual(params['query'], '{system="our"}')
        self.assertEqual(len(response.data['data']['items']), 1)
        self.assertNotIn('AI-only-marker', json.dumps(response.data, default=str))
        self.assertEqual(RuntimeLog.objects.count(), before)

    @patch('ops.central.fetch_loki')
    def test_search_is_escaped_and_ai_tenant_is_server_authorized(self, fetch):
        fetch.return_value = []
        needle = '"} |~ ".*\n\\'
        request_id = str(uuid.uuid4())
        response = self.client.get('/api/ops/central-logs/', {'system': 'neopm-ai', 'q': needle,
            'scope': 'tenant', 'tenant_id': 999999, 'category': 'business', 'level': 'ERROR', 'request_id': request_id})
        self.assertEqual(response.status_code, 200)
        params, space = fetch.call_args.args
        self.assertEqual(space, 'neopm-ai')
        self.assertIn(' |= ' + json.dumps(needle), params['query'])
        self.assertIn('tenant_id="' + str(self.tenant.pk) + '"', params['query'])
        self.assertNotIn('999999', params['query'])
        self.assertIn('request_id="' + request_id + '"', params['query'])

    @patch('ops.central.fetch_loki')
    def test_redaction_and_bounded_preview_do_not_report_preview_as_exact_total(self, fetch):
        row = self.stream(authorization='Bearer hidden-key', password='private-password', message='Bearer private-token')
        row['values'] *= 3
        fetch.return_value = [row]
        response = self.client.get('/api/ops/central-logs/?system=our&limit=2').data['data']
        self.assertEqual(len(response['items']), 2)
        self.assertTrue(response['has_more'])
        self.assertNotIn('total', response)
        body = json.dumps(response, default=str)
        for value in ['hidden-key', 'private-password', 'private-token']:
            self.assertNotIn(value, body)

    @patch('ops.central.fetch_loki')
    def test_legacy_lines_and_payload_system_cannot_spoof_stream_identity(self, fetch):
        row = self.stream(system='our', message='固定系统')
        row['values'].append(['1792108800000000001', 'legacy password=hidden-value'])
        fetch.return_value = [row]
        data = self.client.get('/api/ops/central-logs/?system=our').data['data']
        self.assertEqual(len(data['items']), 2)
        self.assertEqual(data['items'][0]['system'], 'our')
        self.assertNotIn('hidden-value', json.dumps(data, default=str))

    @patch('ops.central.fetch_loki', side_effect=RuntimeError('internal-endpoint-secret'))
    def test_backend_failure_is_clear_and_hides_infrastructure_details(self, fetch):
        response = self.client.get('/api/ops/central-logs/?system=our')
        self.assertEqual(response.status_code, 503)
        self.assertIn('Loki', response.data['message'])
        self.assertNotIn('internal-endpoint-secret', json.dumps(response.data, default=str))

    @patch('ops.central.fetch_loki')
    def test_invalid_bounds_and_unknown_system_never_query_loki(self, fetch):
        for values in [{'system':'unknown'}, {'system':'our','limit':201}, {'system':'our','service':'{}'},
            {'system':'our','date_from':'2026-01-01T00:00:00Z','date_to':'2026-03-01T00:00:00Z'},
            {'system':'our','date_from':'2026-03-01T00:00:00Z','date_to':'2026-01-01T00:00:00Z'}]:
            self.assertEqual(self.client.get('/api/ops/central-logs/', values).status_code, 400)
        fetch.assert_not_called()


@override_settings(OPS_LOKI_URL='http://loki:3100')
class LokiTransportTests(SimpleTestCase):
    @patch('ops.central.build_opener')
    def test_fixed_origin_and_tenant_header_with_bounded_read(self, build):
        body = json.dumps({'status':'success','data':{'resultType':'streams','result':[]}}).encode()
        response = build.return_value.open.return_value.__enter__.return_value
        response.read.return_value = body
        self.assertEqual(fetch_loki({'query':'{system="our"}'}, 'our'), [])
        request = build.return_value.open.call_args.args[0]
        self.assertEqual(request.get_header('X-scope-orgid'), 'our')
        self.assertTrue(request.full_url.startswith('http://loki:3100/loki/api/v1/query_range?'))
        self.assertEqual(build.return_value.open.call_args.kwargs['timeout'], 10)
        response.read.assert_called_once_with(4 * 1024 * 1024 + 1)

    @override_settings(OPS_LOKI_URL='http://user:secret@loki:3100/path')
    @patch('ops.central.build_opener')
    def test_invalid_deployment_origin_never_opens_connection(self, build):
        with self.assertRaises(Exception):
            fetch_loki({}, 'our')
        build.assert_not_called()
