"""本地 SQLite 适配：避免 Web 日志写入与 Worker 的读后写事务相互冲突。"""
from django.db.backends.sqlite3.base import DatabaseWrapper as SQLiteDatabaseWrapper


class DatabaseWrapper(SQLiteDatabaseWrapper):
    def init_connection_state(self):
        super().init_connection_state()
        if not self.is_in_memory_db():
            # 只在模式尚未配置时切换，正常新连接不会反复执行模式变更。
            with self.cursor() as cursor:
                cursor.execute('PRAGMA journal_mode')
                if cursor.fetchone()[0].lower() != 'wal':
                    cursor.execute('PRAGMA journal_mode=WAL')
                    cursor.fetchone()

    def _start_transaction_under_autocommit(self):
        # 先取得写入资格再读，锁等待发生在事务入口；WAL 单独无法解决读快照升级失败。
        # 继承 Django 原有自动提交和保存点处理，仅改变最外层事务的开始方式。
        self.cursor().execute('BEGIN IMMEDIATE')
