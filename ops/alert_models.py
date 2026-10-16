"""运维告警仅存放规则和运行证据，不导入其他系统的业务数据。"""
import uuid
from django.db import models
from django.utils import timezone


class AlertRule(models.Model):
    KINDS = [('critical_failure', '关键事件失败'), ('consecutive_failure', '连续失败'),
             ('timeout', '任务运行超时'), ('missed', '定时任务漏执行')]
    system_id = models.CharField(max_length=80)
    tenant_id = models.PositiveBigIntegerField(null=True, blank=True)
    scope_key = models.CharField(max_length=120)
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=30, choices=KINDS)
    service = models.CharField(max_length=80, blank=True)
    event_codes = models.JSONField(default=list)
    threshold = models.PositiveIntegerField(default=3)
    window_seconds = models.PositiveIntegerField(default=3600)
    timeout_seconds = models.PositiveIntegerField(default=600)
    interval_seconds = models.PositiveIntegerField(default=3600)
    grace_seconds = models.PositiveIntegerField(default=300)
    is_enabled = models.BooleanField(default=True)
    enabled_since = models.DateTimeField(default=timezone.now)
    created_by = models.PositiveBigIntegerField()
    updated_by = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    last_successful_check_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=200, blank=True)

    class Meta:
        db_table = 'ops_alert_rule'
        constraints = [models.UniqueConstraint(fields=['scope_key', 'name'], name='ops_alert_rule_name')]


class MonitorAlert(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    rule = models.ForeignKey(AlertRule, on_delete=models.PROTECT, related_name='alerts')
    kind = models.CharField(max_length=30, choices=AlertRule.KINDS, default='critical_failure')
    state = models.CharField(max_length=12, default='firing', choices=[
        ('firing', '告警中'), ('recovered', '已恢复'), ('disabled', '已停用')])
    severity = models.CharField(max_length=10, choices=[('warning', '警告'), ('critical', '严重')])
    title = models.CharField(max_length=200)
    actual = models.PositiveIntegerField(default=0)
    threshold = models.PositiveIntegerField(default=1)
    evidence = models.JSONField(default=dict)
    first_seen_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    acknowledged_by = models.PositiveBigIntegerField(null=True, blank=True)

    class Meta:
        db_table = 'ops_monitor_alert'
        constraints = [models.UniqueConstraint(fields=['rule'], condition=models.Q(state='firing'),
                                               name='ops_one_active_alert')]
        indexes = [models.Index(fields=['state', '-first_seen_at'], name='ops_alert_state_time')]
