"""真实文件、独立线程连接，复现 SQLite 读快照升级失败并验证写事务排队。"""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from django.db import OperationalError
from django.db.utils import ConnectionHandler


@contextmanager
def write_transaction(db):
    # 走 Django atomic 使用的同一连接事务入口，不依赖模拟数据库或模型响应。
    db.set_autocommit(False, force_begin_transaction_with_broken_autocommit=True)
    try:
        yield
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.set_autocommit(True)


class SQLiteRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = str(Path(self.directory.name) / 'runtime.sqlite3')
        with sqlite3.connect(self.path) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE counter (id INTEGER PRIMARY KEY, value INTEGER)')
            db.execute('INSERT INTO counter VALUES (1,0)')

    def connection(self, engine, timeout=2):
        handler = ConnectionHandler({'default': {'ENGINE': engine, 'NAME': self.path, 'OPTIONS': {'timeout': timeout}}})
        return handler['default']

    def workload(self, engine, deferred=False):
        first_read = threading.Event()
        second_trying = threading.Event()
        second_read = threading.Event()
        errors, observed = [], []

        def first():
            db = self.connection(engine)
            try:
                with write_transaction(db), db.cursor() as cursor:
                    cursor.execute('SELECT value FROM counter WHERE id=1')
                    cursor.fetchone()
                    first_read.set()
                    if not second_trying.wait(3):
                        raise AssertionError('Second connection did not start.')
                    # 原实现允许第二连接同时读；修复后它在 BEGIN 等待第一连接提交。
                    inside = second_read.wait(2 if deferred else 0.15)
                    observed.append(inside)
                    cursor.execute('UPDATE counter SET value=value+1 WHERE id=1')
            except Exception as error:
                errors.append(error)
            finally:
                first_read.set()
                db.close()

        def second():
            db = self.connection(engine)
            try:
                if not first_read.wait(3):
                    raise AssertionError('First connection did not read.')
                second_trying.set()
                with write_transaction(db), db.cursor() as cursor:
                    cursor.execute('SELECT value FROM counter WHERE id=1')
                    observed.append(('second_value', cursor.fetchone()[0]))
                    second_read.set()
                    cursor.execute('UPDATE counter SET value=value+1 WHERE id=1')
            except Exception as error:
                errors.append(error)
            finally:
                db.close()

        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(7)
            self.assertFalse(thread.is_alive(), 'SQLite test connection did not finish.')
        with sqlite3.connect(self.path) as db:
            value = db.execute('SELECT value FROM counter WHERE id=1').fetchone()[0]
        return errors, observed, value

    def test_original_deferred_transaction_fails_even_in_wal_mode(self):
        errors, observed, value = self.workload('django.db.backends.sqlite3', deferred=True)
        self.assertTrue(any(isinstance(error, OperationalError) and 'locked' in str(error).lower() for error in errors))
        self.assertIn(True, observed)
        self.assertEqual(value, 1)

    def test_immediate_transaction_serializes_read_then_write(self):
        errors, observed, value = self.workload('config.sqlite_backend')
        self.assertEqual(errors, [])
        self.assertIn(False, observed)
        self.assertIn(('second_value', 1), observed)
        self.assertEqual(value, 2)

    def test_wal_reader_can_read_during_write_transaction(self):
        db = self.connection('config.sqlite_backend')
        try:
            with write_transaction(db), db.cursor() as cursor:
                cursor.execute('UPDATE counter SET value=5 WHERE id=1')
                with sqlite3.connect(self.path, timeout=0.1) as reader:
                    self.assertEqual(reader.execute('SELECT value FROM counter WHERE id=1').fetchone()[0], 0)
            with sqlite3.connect(self.path) as reader:
                self.assertEqual(reader.execute('SELECT value FROM counter WHERE id=1').fetchone()[0], 5)
        finally:
            db.close()

    def test_nested_atomic_savepoints_work_on_custom_backend(self):
        from django.db import connections, transaction
        alias = 'sqlite_runtime_savepoint'
        connections.databases[alias] = {**connections.databases['default'],
            'ENGINE': 'config.sqlite_backend', 'NAME': self.path, 'OPTIONS': {'timeout': 2}, 'ATOMIC_REQUESTS': False}
        try:
            with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
                cursor.execute('UPDATE counter SET value=1 WHERE id=1')
                try:
                    with transaction.atomic(using=alias):
                        cursor.execute('UPDATE counter SET value=2 WHERE id=1')
                        raise ValueError('rollback inner savepoint')
                except ValueError:
                    pass
                cursor.execute('SELECT value FROM counter WHERE id=1')
                self.assertEqual(cursor.fetchone()[0], 1)
            with sqlite3.connect(self.path) as db:
                self.assertEqual(db.execute('SELECT value FROM counter WHERE id=1').fetchone()[0], 1)
        finally:
            connections[alias].close()
            del connections[alias]
            del connections.databases[alias]
