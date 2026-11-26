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
    error_code = models.CharField(max_length=80, blank=True)
    error_message = models.CharField(max_length=300, blank=True)
    deadline_at = models.DateTimeField()

    class Meta:
        db_table = 'ai_data_question'
        ordering = ['id']
        constraints = [models.UniqueConstraint(fields=['conversation', 'request_id'], name='ai_data_question_request')]
