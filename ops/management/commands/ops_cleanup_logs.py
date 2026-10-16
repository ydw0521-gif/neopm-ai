"""按配置清理到期日志，不接受客户端路径或任意 SQL。"""
from datetime import timedelta
from pathlib import Path
from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone
from ops.events import emit
from ops.models import RuntimeLog


class Command(BaseCommand):
    help = '按保留期限清理运行日志索引和旧 JSON 日志文件。'

    def handle(self, *args, **options):
        cutoff = timezone.now() - timedelta(days=settings.OPS_LOG_RETENTION_DAYS)
        removed = 0
        while True:
            ids = list(RuntimeLog.objects.filter(created_at__lt=cutoff).order_by('created_at').values_list('pk', flat=True)[:1000])
            if not ids:
                break
            count, _ = RuntimeLog.objects.filter(pk__in=ids).delete()
            removed += count
        directory = Path(settings.OPS_LOG_DIR).resolve()
        for path in directory.glob('runtime-*.jsonl*'):
            # 仅操作固定日志目录内普通文件，不跟随目录外的链接。
            if not path.is_symlink() and path.is_file() and path.resolve().parent == directory and path.stat().st_mtime < cutoff.timestamp():
                try:
                    path.unlink()
                except OSError:
                    # 其他进程仍占用文件时留待下次维护，不影响索引清理。
                    continue
        emit('maintenance.completed', message='运行日志到期清理完成', source='maintenance', removed=removed)
        self.stdout.write('已清理到期日志索引：' + str(removed))
