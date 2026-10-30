"""在真实 PostgreSQL 上验证跨连接容量预留，SQLite 不承担并发证明。"""
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from unittest import skipUnless
from unittest.mock import patch
from django.db import connection, close_old_connections
from django.apps import apps
from django.test import TransactionTestCase
from rest_framework.exceptions import Throttled
from ai.errors import AIError
from ai.models import AnalysisTask, CallAttempt, ModelConfiguration
from ai.security import encrypt
from ai.services import create_task, invoke
from .models import Tenant, User, IntegrationClient, ExternalIdentity
from .system_auth import rotate


@skipUnless(connection.vendor == 'postgresql', '需要真实 PostgreSQL 行锁')
class PostgresCapacityTests(TransactionTestCase):
    # 向量表由迁移 SQL 创建；测试清理需级联处理其外键。
    available_apps = [app.name for app in apps.get_app_configs()]
    def setUp(self):
        self.tenant = Tenant.objects.create(name='并发验证租户')
        self.client_record = IntegrationClient.objects.create(name='并发验证系统', tenant=self.tenant,
            scopes=['analysis'], max_pending=2, max_concurrency=2)
        rotate(self.client_record)
        self.users = []
        for index in range(8):
            user = User.objects.create_user(username=f'system-{index}', tenant=self.tenant, is_integration_identity=True)
            ExternalIdentity.objects.create(client=self.client_record, user=user, external_id=str(index))
            self.users.append(user.pk)
        self.config = ModelConfiguration.objects.create(name='容量验证模型', tenant_id=self.tenant.pk,
            base_url='https://models.example.com/v1', model='test', encrypted_api_key=encrypt('fixture'), max_concurrency=20)

    def test_parallel_submissions_do_not_exceed_system_queue_capacity(self):
        def submit(index):
            close_old_connections()
            try:
                user = User.objects.get(pk=self.users[index])
                create_task(user, self.tenant.pk, {'scenario': 'contract_extract', 'configuration_id': self.config.pk,
                    'text': '合同金额100万元', 'idempotency_key': f'parallel-{index}'})
                return True
            except Throttled:
                return False
            finally:
                close_old_connections()
        with patch('ai.services.enqueue'):
            with ThreadPoolExecutor(max_workers=8) as pool:
                accepted = list(pool.map(submit, range(8)))
        self.assertEqual(sum(accepted), 2)
        self.assertEqual(AnalysisTask.objects.filter(status=AnalysisTask.PENDING).count(), 2)

    def test_parallel_model_calls_cannot_exceed_system_concurrency(self):
        release = threading.Event()
        entered = threading.Event()
        guard = threading.Lock()
        count = [0]
        def provider(*args, **kwargs):
            with guard:
                count[0] += 1
                if count[0] == 2:
                    entered.set()
            if not release.wait(15):
                raise RuntimeError('受控调用未被释放')
            return '{}', {'input_tokens': 3, 'output_tokens': 4}
        def call(index):
            close_old_connections()
            try:
                invoke(self.config.pk, self.tenant.pk, self.users[index], [])
                return True
            except AIError as error:
                if error.code != 'concurrency_limit':
                    raise
                return False
            finally:
                close_old_connections()
        with patch('ai.services.provider.complete', side_effect=provider):
            with ThreadPoolExecutor(max_workers=8) as pool:
                futures = [pool.submit(call, index) for index in range(8)]
                try:
                    self.assertTrue(entered.wait(10))
                    finished, running = wait(futures, timeout=2)
                    self.assertEqual(len(finished), 6)
                    self.assertEqual(CallAttempt.objects.filter(status='running').count(), 2)
                finally:
                    release.set()
                accepted = [future.result(timeout=10) for future in futures]
        self.assertEqual(sum(accepted), 2)
        self.config.refresh_from_db()
        self.assertEqual(self.config.calls_used, 2)
