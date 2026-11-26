"""回收超时任务与到期 AI 内容；--watch 常驻执行，不依赖外部 cron 或 Celery Beat。"""
import time

from django.core.management.base import BaseCommand, CommandError

from ai.services import cleanup


class Command(BaseCommand):
    help = 'Recover expired AI tasks and remove expired AI results (never business data).'

    def add_arguments(self, parser):
        parser.add_argument('--watch', action='store_true')
        parser.add_argument('--interval', type=int, default=60)

    def handle(self, *args, **options):
        if not 10 <= options['interval'] <= 3600:
            raise CommandError('回收间隔须在 10 至 3600 秒之间。')
        try:
            while True:
                count = cleanup()
                from ai.circuit import schedule_checks
                schedule_checks()
                from accounts.channel_delivery import cleanup_deliveries
                cleanup_deliveries()
                self.stdout.write('Removed %s expired AI tasks.' % count)
                self.stdout.flush()
                if not options['watch']:
                    return
                time.sleep(options['interval'])
        except KeyboardInterrupt:
            return
