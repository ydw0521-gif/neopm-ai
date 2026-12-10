import uuid
from django.db import models
from ai.models import TenantRecord, ModelConfiguration


class EmbeddingConfiguration(TenantRecord):
    configuration = models.OneToOneField(ModelConfiguration, on_delete=models.PROTECT)
    dimensions = models.PositiveIntegerField()
    batch_size = models.PositiveIntegerField(default=16)

    class Meta:
        db_table = 'ai_knowledge_embedding'
        permissions = [('manage_knowledge', 'Can manage tenant knowledge bases and documents')]


class KnowledgeBase(TenantRecord):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=1000, blank=True)
    is_enabled = models.BooleanField(default=True)
    is_shared = models.BooleanField(default=False)
    owner_id = models.PositiveBigIntegerField()
    organization_policy = models.JSONField(default=dict, blank=True)
    access_mode = models.CharField(max_length=12, default='all', choices=[('all', '租户内全员'), ('restricted', '指定角色')])
    embedding = models.ForeignKey(EmbeddingConfiguration, null=True, on_delete=models.PROTECT)
    # 默认值即参数化前 index.ranked() 里的常量，保证迁移后检索行为不变。
    top_k = models.PositiveSmallIntegerField(default=6)
    semantic_threshold = models.FloatField(default=0.30)
    lexical_threshold = models.FloatField(default=0.35)
    semantic_weight = models.FloatField(default=0.70)
    chunking_config = models.JSONField(default=dict)

    class Meta:
        db_table = 'ai_knowledge_base'
        constraints = [models.UniqueConstraint(fields=['tenant_id', 'name'], name='ai_kb_tenant_name')]


class KnowledgeDocument(TenantRecord):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT, related_name='documents')
    title = models.CharField(max_length=200)
    owner_id = models.PositiveBigIntegerField()
    organization_policy = models.JSONField(default=dict, blank=True)
    access_mode = models.CharField(max_length=12, default='inherit', choices=[('inherit', '继承知识库'), ('restricted', '指定角色')])
    is_enabled = models.BooleanField(default=True)
    is_deleted = models.BooleanField(default=False)
    published_version = models.ForeignKey('KnowledgeVersion', null=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        db_table = 'ai_knowledge_document'


class KnowledgeVersion(TenantRecord):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(KnowledgeDocument, on_delete=models.CASCADE, related_name='versions')
    number = models.PositiveIntegerField()
    owner_id = models.PositiveBigIntegerField()
    filename = models.CharField(max_length=200)
    digest = models.CharField(max_length=64)
    chunking_config = models.JSONField(default=dict)
    chunking_fingerprint = models.CharField(max_length=64, default='', blank=True)
    encrypted_source = models.TextField()
    status = models.CharField(max_length=20, default='queued', db_index=True)
    stage = models.CharField(max_length=30, default='queued')
    encrypted_segments = models.TextField(blank=True)
    embedding = models.ForeignKey(EmbeddingConfiguration, null=True, on_delete=models.PROTECT)
    chunk_count = models.PositiveIntegerField(default=0)
    attempts = models.PositiveIntegerField(default=0)
    run_id = models.UUIDField(null=True)
    deadline_at = models.DateTimeField(null=True)
    error_code = models.CharField(max_length=64, blank=True)
    error_message = models.CharField(max_length=250, blank=True)
    published_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        db_table = 'ai_knowledge_version'
        constraints = [models.UniqueConstraint(fields=['document', 'number'], name='ai_kv_document_number'),
            models.UniqueConstraint(fields=['document', 'digest', 'chunking_fingerprint'], name='ai_kv_document_digest')]


class KnowledgeChunk(TenantRecord):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    version = models.ForeignKey(KnowledgeVersion, on_delete=models.CASCADE, related_name='chunks')
    sequence = models.PositiveIntegerField()
    location = models.CharField(max_length=120)
    encrypted_text = models.TextField()
    embedding = models.JSONField(default=list)

    class Meta:
        db_table = 'ai_knowledge_chunk'
        constraints = [models.UniqueConstraint(fields=['version', 'sequence'], name='ai_kc_version_sequence')]


class KnowledgeBaseGrant(models.Model):
    base = models.ForeignKey(KnowledgeBase, on_delete=models.CASCADE, related_name='role_grants')
    role_id = models.CharField(max_length=128)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['base', 'role_id'], name='ai_kb_role_grant')]


class KnowledgeDocumentGrant(models.Model):
    document = models.ForeignKey(KnowledgeDocument, on_delete=models.CASCADE, related_name='role_grants')
    role_id = models.CharField(max_length=128)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['document', 'role_id'], name='ai_kd_role_grant')]
