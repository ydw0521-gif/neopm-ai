import json
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Tenant, User
from ops.alert_models import AlertRule
from ops.alerting import records_for
from ops.file_sources import FileSourceError, read_files
from ops.models import RuntimeLog
from ops.source_models import FileLogSource


class FileSourceTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.directory = self.root / 'crm'
        self.directory.mkdir()
        self.settings_override = override_settings(OPS_LOG_ALLOWED_ROOTS=[str(self.root)], OPS_LOG_SYSTEMS=[])
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.tenant = Tenant.objects.create(name='文件日志测试')
        self.admin = User.objects.create_user(username='file-admin', tenant=self.tenant, is_superuser=True)
        self.client = APIClient()
        self.login(self.admin)
        self.now = timezone.now()

    def login(self, user):
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(AccessToken.for_user(user)))

    def config(self, **changes):
        return {'id': 'crm', 'name': 'CRM 系统', 'directory': str(self.directory), 'pattern': '*.log*',
                'encoding': 'utf-8', 'timezone': 'Asia/Hong_Kong', 'service': 'crm-web', 'is_enabled': True, **changes}

    def create(self, **changes):
        response = self.client.post('/api/ops/log-sources/', self.config(**changes), format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return FileLogSource.objects.get(pk=response.data['data']['id'])

    def write(self, name='app.log', **fields):
        payload = {'created_at': self.now.isoformat(), 'message': 'crm-only-marker', 'level': 'INFO', **fields}
        (self.directory / name).write_text(json.dumps(payload) + '\n', encoding='utf8')

    def read(self, **query):
        return self.client.get('/api/ops/central-logs/', {'system': 'crm', **query})

    def test_create_edit_disable_enable_and_probe_with_no_database_import(self):
        self.write(password='private-value', message='Bearer private-token')
        self.create()
        result = self.client.get('/api/ops/log-systems/').data['data']['items']
        self.assertEqual(result[-1]['backend'], 'file')
        self.assertNotIn('directory', result[-1])
        before = RuntimeLog.objects.count()
        response = self.client.post('/api/ops/log-sources/crm/probe/')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['data']['scanned_files'], 1)
        self.assertNotIn('private-value', json.dumps(response.data))
        self.assertNotIn('private-token', json.dumps(response.data))
        self.assertEqual(RuntimeLog.objects.count(), before)
        self.assertEqual(self.client.patch('/api/ops/log-sources/crm/', {'name': '客户管理'}, format='json').status_code, 200)
        self.assertEqual(self.client.patch('/api/ops/log-sources/crm/', {'is_enabled': False}, format='json').status_code, 200)
        self.assertEqual(self.read().status_code, 400)
        self.assertEqual(self.client.patch('/api/ops/log-sources/crm/', {'is_enabled': True}, format='json').status_code, 200)
        self.assertEqual(self.read().status_code, 200)

    def test_log_viewer_cannot_configure_probe_or_query_files(self):
        self.create()
        user = User.objects.create_user(username='file-viewer', tenant=self.tenant)
        user.user_permissions.add(Permission.objects.get(codename='view_runtimelog', content_type__app_label='ops'))
        self.login(user)
        for response in [self.client.get('/api/ops/log-sources/'), self.client.post('/api/ops/log-sources/', self.config(), format='json'),
                         self.client.patch('/api/ops/log-sources/crm/', {'is_enabled': False}, format='json'),
                         self.client.post('/api/ops/log-sources/crm/probe/'), self.read()]:
            self.assertEqual(response.status_code, 403)
        self.assertEqual(len(self.client.get('/api/ops/log-systems/').data['data']['items']), 1)

    def test_directory_pattern_timezone_identity_validation(self):
        for changes in [{'directory': str(self.root.parent)}, {'directory': 'relative/path'},
                        {'directory': str(self.root / 'missing')}, {'pattern': '../*.log'}, {'pattern': '**/*.log'},
                        {'timezone': 'Invalid/Zone'}, {'id': 'neopm-ai'}, {'encoding': 'utf-16'}]:
            response = self.client.post('/api/ops/log-sources/', self.config(**changes), format='json')
            self.assertEqual(response.status_code, 400, changes)
        self.create()
        self.assertEqual(self.client.patch('/api/ops/log-sources/crm/', {'id': 'other'}, format='json').status_code, 400)
        self.assertEqual(self.client.post('/api/ops/log-sources/', self.config(), format='json').status_code, 400)

    def test_json_plaintext_rotation_filters_order_and_source_isolation(self):
        self.create()
        self.write('app.log.1', level='ERROR', category='business', event_code='sync.failed', system='other', service='untrusted')
        moment = (self.now - timedelta(seconds=2)).astimezone(timezone.get_current_timezone()).strftime('%Y-%m-%d %H:%M:%S')
        (self.directory / 'app.log').write_text(moment + ' WARN plain-warning\n    at module.function\n', encoding='utf8')
        (self.directory / 'ignored.txt').write_text('other-secret-marker\n', encoding='utf8')
        (self.root / 'another').mkdir()
        (self.root / 'another' / 'app.log').write_text('other-system-marker\n', encoding='utf8')
        response = self.read(limit=1)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data['data']['has_more'])
        event = response.data['data']['items'][0]
        self.assertEqual((event['system'], event['service']), ('crm', 'crm-web'))
        self.assertNotIn('other-system-marker', json.dumps(response.data, default=str))
        self.assertEqual(len(self.read(level='ERROR', category='business').data['data']['items']), 1)
        rows = self.read(q='plain-warning', problems=True).data['data']['items']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['level'], 'WARNING')
        self.assertIn('at module.function', rows[0]['payload']['message'])
        self.assertEqual(self.read(service='other').data['data']['items'], [])
        self.assertEqual(self.read(date_from=(self.now + timedelta(seconds=1)).isoformat(),
                                   date_to=(self.now + timedelta(seconds=2)).isoformat()).data['data']['items'], [])

    def test_request_task_filters_and_old_records(self):
        import uuid
        self.create()
        request_id, task_id = str(uuid.uuid4()), str(uuid.uuid4())
        self.write(request_id=request_id, task_id=task_id)
        self.write('old.log', created_at=(self.now - timedelta(days=2)).isoformat())
        self.assertEqual(len(self.read(request_id=request_id, task_id=task_id).data['data']['items']), 1)
        self.assertEqual(self.read(task_id=str(uuid.uuid4())).data['data']['items'], [])

    def test_no_timestamp_uses_marked_mtime_and_gb18030(self):
        self.create(encoding='gb18030')
        (self.directory / 'app.log').write_bytes('ERROR 数据库故障\n'.encode('gb18030'))
        response = self.read()
        item = response.data['data']['items'][0]
        self.assertEqual(item['timestamp_source'], 'file_mtime')
        self.assertIn('数据库故障', item['message'])

    def test_root_revoked_or_directory_removed_returns_explicit_unavailable(self):
        self.create()
        with override_settings(OPS_LOG_ALLOWED_ROOTS=[]):
            self.assertEqual(self.read().status_code, 503)
        self.directory.rmdir()
        response = self.read()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(str(self.directory), json.dumps(response.data))

    def test_tail_limits_partial_line_and_file_count_report_incomplete(self):
        source = self.create().system()
        (self.directory / 'app.log').write_text('INFO old\n' * 30 + 'ERROR fresh\nunfinished-secret', encoding='utf8')
        with patch('ops.file_sources.TAIL_BYTES', 100):
            result = read_files(source, {}, self.now - timedelta(days=1), timezone.now())
        self.assertTrue(result['scan_truncated'])
        self.assertTrue(any('fresh' in event['message'] for event in result['items']))
        self.assertNotIn('unfinished-secret', json.dumps(result))
        self.write('app.log.1')
        with patch('ops.file_sources.MAX_FILES', 1):
            self.assertTrue(self.read().data['data']['scan_truncated'])

    def test_symlink_escape_is_never_opened(self):
        self.create()
        with tempfile.TemporaryDirectory() as outside:
            target = Path(outside) / 'secret.log'
            target.write_text('outside-private-marker\n')
            try:
                os.symlink(target, self.directory / 'app.log')
            except OSError:
                self.skipTest('This Windows account cannot create symbolic links')
            self.assertEqual(self.read().data['data']['items'], [])
            self.assertEqual(self.client.post('/api/ops/log-sources/', self.config(id='escape', directory=outside), format='json').status_code, 400)

    def test_scanned_file_replaced_before_open_is_rejected(self):
        source = self.create().system()
        self.write()
        real_open = os.open
        def replace(path, flags):
            path.unlink()
            path.write_text('outside-private-marker\n')
            return real_open(path, flags)
        with patch('ops.file_sources.os.open', side_effect=replace):
            with self.assertRaises(FileSourceError):
                read_files(source, {}, self.now - timedelta(days=1), timezone.now())

    def test_file_truncated_between_scan_and_open_is_rejected(self):
        """原地截断（copytruncate 轮转，以及 Linux 复用 inode 的替换）dev/ino 都不变，只能靠“日志只增不减”挡住。"""
        source = self.create().system()
        self.write()
        real_open = os.open
        def truncate(path, flags):
            path.write_text('outside-private-marker\n')
            return real_open(path, flags)
        with patch('ops.file_sources.os.open', side_effect=truncate):
            with self.assertRaises(FileSourceError):
                read_files(source, {}, self.now - timedelta(days=1), timezone.now())

    def test_appended_file_between_scan_and_open_is_still_read(self):
        """日志在扫描后继续追加是正常场景，体积变大不能被上面的守卫误判为替换。"""
        source = self.create().system()
        self.write()
        real_open, original = os.open, (self.directory / 'app.log').read_text(encoding='utf8')
        def append(path, flags):
            path.write_text(original + json.dumps({'created_at': self.now.isoformat(),
                'message': 'appended-marker', 'level': 'INFO'}) + '\n', encoding='utf8')
            return real_open(path, flags)
        with patch('ops.file_sources.os.open', side_effect=append):
            result = read_files(source, {}, self.now - timedelta(days=1), timezone.now())
        self.assertEqual([event['message'] for event in result['items']], ['crm-only-marker', 'appended-marker'])

    def test_file_events_feed_alerts_and_incomplete_window_never_recovers(self):
        source = self.create().system()
        self.write(level='ERROR', event_code='sync.failed')
        rule = AlertRule.objects.create(system_id='crm', scope_key='crm:system', name='同步失败',
            kind='critical_failure', event_codes=['sync.failed'], created_by=self.admin.pk, updated_by=self.admin.pk)
        rows = records_for(rule, source, self.now - timedelta(minutes=1), timezone.now())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['event_code'], 'sync.failed')
        with patch('ops.file_sources.TAIL_BYTES', 5):
            with self.assertRaisesRegex(ValueError, 'incomplete'):
                records_for(rule, source, self.now - timedelta(minutes=1), timezone.now())

    def test_empty_directory_is_success_and_arbitrary_browser_path_is_ignored(self):
        self.create()
        response = self.read(directory=str(self.root.parent), pattern='*')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['data']['items'], [])
        self.assertFalse(response.data['data']['scan_truncated'])
