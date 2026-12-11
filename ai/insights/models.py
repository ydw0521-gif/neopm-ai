"""Native data connections and encrypted question history; no SQLBot code dependency."""
import uuid
from django.db import models
from ai.models import TenantRecord


class DataSource(TenantRecord):
    name = models.CharField(max_length=100)
    host = models.CharField(max_length=253)
    port = models.PositiveIntegerField(default=5432)
    database = models.CharField(max_length=128)
    username = models.CharField(max_length=128)
    encrypted_password = models.TextField()
    schema = models.CharField(max_length=128, default='public')
    sslmode = models.CharField(max_length=20, default='prefer')
    description = models.TextField(blank=True)
    knowledge_base = models.ForeignKey('ai.KnowledgeBase', null=True, blank=True, on_delete=models.SET_NULL)
    is_enabled = models.BooleanField(default=True)
    metadata = models.JSONField(default=list, blank=True)
    synced_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = 'ai_data_source'
        constraints = [models.UniqueConstraint(fields=['tenant_id', 'name'], name='ai_data_source_tenant_name')]


class DataConversation(TenantRecord):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner_id = models.PositiveBigIntegerField(db_index=True)
    source = models.ForeignKey(DataSource, on_delete=models.PROTECT)
    title = models.CharField(max_length=100, default='新问数会话')
    configuration = models.ForeignKey('ai.ModelConfiguration', null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        db_table = 'ai_data_conversation'
        ordering = ['-updated_at']


class DataQuestion(TenantRecord):
    conversation = models.ForeignKey(DataConversation, on_delete=models.CASCADE, related_name='questions')
    request_id = models.UUIDField()
    encrypted_question = models.TextField()
    encrypted_result = models.TextField(blank=True)
    source_revision = models.PositiveIntegerField()
    status = models.CharField(max_length=16, default='running')
    stage = models.CharField(max_length=32, default='preparing')
    error_code = models.CharField(max_length=80, blank=True)
    error_message = models.CharField(max_length=300, blank=True)
    deadline_at = models.DateTimeField()

    class Meta:
        db_table = 'ai_data_question'
        ordering = ['id']
        constraints = [models.UniqueConstraint(fields=['conversation', 'request_id'], name='ai_data_question_request')]


class DataDashboard(TenantRecord):
    tabs = models.JSONField(default=list, blank=True)
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner_id = models.PositiveBigIntegerField(db_index=True)
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=1000, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = 'ai_data_dashboard'


class DataDashboardCard(TenantRecord):
    tab_id = models.CharField(max_length=36, blank=True, default='')
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dashboard = models.ForeignKey(DataDashboard, on_delete=models.CASCADE, related_name='cards')
    source = models.ForeignKey(DataSource, on_delete=models.PROTECT)
    origin_question = models.ForeignKey(DataQuestion, null=True, on_delete=models.SET_NULL)
    request_id = models.UUIDField()
    title = models.CharField(max_length=120)
    presentation = models.JSONField(default=dict)
    position = models.PositiveIntegerField(default=0)
    width = models.PositiveIntegerField(default=6)
    revision = models.PositiveIntegerField(default=1)
    source_revision = models.PositiveIntegerField()
    encrypted_sql = models.TextField()
    encrypted_result = models.TextField(blank=True)
    refreshed_at = models.DateTimeField(null=True)
    error_message = models.CharField(max_length=300, blank=True)
    refresh_token = models.UUIDField(null=True)
    busy_until = models.DateTimeField(null=True)

    class Meta:
        db_table = 'ai_data_dashboard_card'
        constraints = [models.UniqueConstraint(fields=['dashboard', 'request_id'], name='ai_dashboard_card_request')]
