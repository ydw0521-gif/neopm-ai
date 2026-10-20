"""显式恢复超时或未投递任务；不能自动发起付费重试。"""
from datetime import timedelta
from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone
from ai.knowledge.models import KnowledgeVersion


class Command(BaseCommand):
    help = '将超时或排队超过30分钟的知识任务标记失败，由管理员明确重试。'

    def handle(self, *args, **options):
        now = timezone.now()
        count = KnowledgeVersion.objects.filter(
            Q(status='running', deadline_at__lte=now) | Q(status='queued', created_at__lt=now-timedelta(minutes=30))
        ).update(status='failed', stage='finished', error_code='knowledge_worker_timeout',
            error_message='处理任务已超时，请确认队列状态后重试。', run_id=None, deadline_at=None, finished_at=now)
        self.stdout.write('Marked stale knowledge tasks: ' + str(count))
