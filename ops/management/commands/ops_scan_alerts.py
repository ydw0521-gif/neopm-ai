"""可独立于业务 worker 运行的告警扫描器。"""
import json
import time
from django.core.management.base import BaseCommand, CommandError
from ops.alerting import scan_rules


class Command(BaseCommand):
    help = '检查运维告警；--watch 持续每分钟扫描，无需 Celery 或模型调用。'

    def add_arguments(self, parser):
        parser.add_argument('--watch', action='store_true')
        parser.add_argument('--interval', type=int, default=60)

    def handle(self, *args, **options):
        if not 10 <= options['interval'] <= 3600:
            raise CommandError('扫描间隔须在 10 至 3600 秒之间。')
        try:
            while True:
                result = scan_rules()
                self.stdout.write(json.dumps(result, ensure_ascii=False))
                if not options['watch']:
                    if result['errors']:
                        raise CommandError('部分规则检查失败。')
                    return
                time.sleep(options['interval'])
        except KeyboardInterrupt:
            return
