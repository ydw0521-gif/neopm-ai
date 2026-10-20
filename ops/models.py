from .source_models import DockerLogSource, FileLogSource
import uuid
from .alert_models import AlertRule, MonitorAlert  # 注册独立运维告警表。
from django.db import models
from django.utils import timezone


class RuntimeLog(models.Model):
    """可搜索的脱敏运行事件，含限长请求/响应快照，不保存凭证及思考正文。"""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    level = models.CharField(max_length=8)
    source = models.CharField(max_length=16)
    event_code = models.CharField(max_length=80)
    message = models.CharField(max_length=240)
    tenant_id = models.PositiveBigIntegerField(null=True, blank=True)
    actor_id = models.PositiveBigIntegerField(null=True, blank=True)
    request_id = models.UUIDField(null=True, blank=True, db_index=True)
    task_id = models.UUIDField(null=True, blank=True, db_index=True)
    error_code = models.CharField(max_length=64, blank=True)
    process_id = models.PositiveIntegerField()
    component = models.CharField(max_length=100)
    metadata = models.JSONField(default=dict)
    stack = models.JSONField(default=list)
    search_text = models.TextField(blank=True)

    class Meta:
        db_table = 'ops_runtime_log'
        ordering = ['-created_at', '-id']
        permissions = [('cross_tenant_access', 'Can switch operational tenant context')]
        indexes = [models.Index(fields=['tenant_id', '-created_at'], name='ops_log_tenant_time'),
                   models.Index(fields=['level', '-created_at'], name='ops_log_level_time')]
