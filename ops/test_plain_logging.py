import json
import logging
import uuid
from unittest.mock import patch
from django.test import TestCase
from ops.events import emit, log_context
from ops.logging import SafeJsonFormatter
from ops.models import RuntimeLog
from ops.tests import indexed_events
from ops.views import log_data


class PlainLoggingTests(TestCase):
    def test_standard_logger_keeps_text_context_location_and_searchability(self):
        request_id = str(uuid.uuid4())
        logger = logging.getLogger('neopm.runtime.contract')
        with indexed_events(), log_context(tenant_id=7, actor_id=9, request_id=request_id, source='web'):
            logger.info('已读取合同 %s，共 %s 页', '样例合同', 3, extra={'fields': {'pages': 3, 'parser': 'pdf'}})
        row = RuntimeLog.objects.get()
        self.assertIn('已读取合同 样例合同，共 3 页', row.message)
        self.assertEqual(row.tenant_id, 7)
        self.assertEqual(row.actor_id, 9)
        self.assertEqual(str(row.request_id), request_id)
        self.assertEqual(row.metadata['fields'], {'pages': 3, 'parser': 'pdf'})
        self.assertIn('test_plain_logging.py', row.metadata['file'])
        self.assertIn('已读取合同', row.search_text)
        self.assertEqual(log_data(row)['description'], row.message)

    def test_new_event_and_message_need_no_catalog_and_known_event_does_not_overwrite_text(self):
        with indexed_events():
            emit('custom.import_ready', message='已导入三份项目资料', duration_ms=18)
            emit('task.started', message='正在分析用户选择的两份资料')
            emit(message='无需事件编号也可以写日志')
        self.assertEqual(RuntimeLog.objects.count(), 3)
        row = RuntimeLog.objects.get(event_code='task.started')
        self.assertEqual(log_data(row)['description'], '正在分析用户选择的两份资料')
        self.assertTrue(RuntimeLog.objects.filter(event_code='application.log').exists())

    def test_direct_message_and_nested_fields_share_redaction_and_identity_cannot_be_spoofed(self):
        logger = logging.getLogger('neopm.runtime.contract')
        with indexed_events(), log_context(tenant_id=7):
            logger.warning('调用失败：%s，Bearer secret-bearer', 'private-shared-secret', extra={'fields': {
                'api_key': 'private-shared-secret', 'nested': {'password': 'hidden-pass'},
                'reasoning_content': 'private-thought', 'tenant_id': 999, 'service': 'spoofed'}})
        row = RuntimeLog.objects.get()
        encoded = json.dumps(log_data(row, detail=True), default=str)
        for value in ['private-shared-secret', 'secret-bearer', 'hidden-pass', 'private-thought']:
            self.assertNotIn(value, encoded)
        self.assertEqual(row.tenant_id, 7)
        self.assertNotEqual(row.metadata['service'], 'spoofed')

    def test_plain_log_exception_keeps_location_without_exception_message(self):
        logger = logging.getLogger('neopm.runtime.contract')
        with indexed_events():
            try:
                raise RuntimeError('private-exception-body')
            except RuntimeError:
                logger.exception('合同解析失败，请核实文件格式')
        row = RuntimeLog.objects.get()
        self.assertEqual(row.metadata['exception_type'], 'RuntimeError')
        self.assertTrue(row.stack)
        self.assertNotIn('private-exception-body', row.search_text)

    def test_other_tenant_does_not_inherit_direct_logger_context(self):
        logger = logging.getLogger('neopm.runtime.contract')
        with indexed_events():
            with log_context(tenant_id=7): logger.info('甲租户日志')
            with log_context(tenant_id=8): logger.info('乙租户日志')
            logger.info('系统日志')
        self.assertEqual(RuntimeLog.objects.get(message='甲租户日志').tenant_id, 7)
        self.assertEqual(RuntimeLog.objects.get(message='乙租户日志').tenant_id, 8)
        self.assertIsNone(RuntimeLog.objects.get(message='系统日志').tenant_id)

    def test_unknown_framework_text_is_still_not_captured_and_plain_text_is_bounded(self):
        framework = logging.LogRecord('vendor.http', logging.INFO, __file__, 1, 'private-vendor-body', (), None)
        self.assertNotIn('private-vendor-body', SafeJsonFormatter().format(framework))
        with indexed_events(): logging.getLogger('neopm.runtime.contract').info('长' * 10000)
        self.assertLessEqual(len(RuntimeLog.objects.get().message), 240)
