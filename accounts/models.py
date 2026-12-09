from django.contrib.auth.models import AbstractUser
from django.db import models
from django.core.validators import MinValueValidator, MaxValueValidator
import uuid


class Tenant(models.Model):
    """独立服务的租户作用域；与原系统租户的映射由后续接入约定。"""
    name = models.CharField(max_length=100, unique=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class User(AbstractUser):
    """本服务独立账号，原系统 JWT 不默认视为本服务登录凭证。"""
    tenant = models.ForeignKey(Tenant, null=True, blank=True, on_delete=models.PROTECT)
    is_locked = models.BooleanField(default=False)
    is_integration_identity = models.BooleanField(default=False, editable=False)
    must_change_password = models.BooleanField(default=False, editable=False)


class IntegrationClient(models.Model):
    """每个接入系统绑定一个租户；密钥仅存哈希，轮换版本撤销已有令牌。"""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100)
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    identity_source = models.ForeignKey('IdentitySource', null=True, blank=True, on_delete=models.PROTECT)
    secret_hash = models.CharField(max_length=256, editable=False)
    credential_version = models.PositiveIntegerField(default=0, editable=False)
    scopes = models.JSONField(default=list)
    is_active = models.BooleanField(default=True)
    read_per_minute = models.PositiveIntegerField(default=300, validators=[MinValueValidator(1), MaxValueValidator(100000)])
    write_per_minute = models.PositiveIntegerField(default=20, validators=[MinValueValidator(1), MaxValueValidator(10000)])
    burst_per_second = models.PositiveIntegerField(default=10, validators=[MinValueValidator(1), MaxValueValidator(1000)])
    max_concurrency = models.PositiveIntegerField(default=2, validators=[MinValueValidator(1), MaxValueValidator(64)])
    max_pending = models.PositiveIntegerField(default=20, validators=[MinValueValidator(1), MaxValueValidator(1000)])
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        permissions = [('manage_integrations', 'Can manage system integration credentials')]


class ExternalIdentity(models.Model):
    """系统+外部用户映射到不可交互登录的独立账号，不按用户名合并。"""
    client = models.ForeignKey(IntegrationClient, on_delete=models.PROTECT)
    external_id = models.CharField(max_length=128)
    tenant_binding = models.ForeignKey('IdentityTenantBinding', null=True, blank=True, on_delete=models.PROTECT)
    user = models.OneToOneField(User, on_delete=models.PROTECT, related_name='external_identity')
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['client', 'external_id'], condition=models.Q(tenant_binding__isnull=True), name='accounts_external_legacy'),
            models.UniqueConstraint(fields=['client', 'tenant_binding', 'external_id'], name='accounts_external_scoped'),
        ]


class IdentitySource(models.Model):
    """客户接入配置；不复制外部租户、用户和角色定义。"""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner_tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)
    is_deleted = models.BooleanField(default=False)
    data_source_id = models.PositiveBigIntegerField(null=True, blank=True)
    multi_tenant = models.BooleanField(default=False)
    encrypted_connection = models.TextField()
    mapping = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['multi_tenant'],
            condition=models.Q(multi_tenant=True, is_deleted=False), name='accounts_one_multi_directory')]


class IdentityTenantBinding(models.Model):
    source = models.ForeignKey(IdentitySource, on_delete=models.PROTECT, related_name='bindings')
    external_tenant_id = models.CharField(max_length=128)
    tenant = models.OneToOneField(Tenant, on_delete=models.PROTECT, related_name='identity_binding')
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['source', 'external_tenant_id'], name='accounts_source_tenant')]


class LocalRole(models.Model):
    """按数据空间隔离的本地业务角色，与平台管理权限分开。"""
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT)
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)
    members = models.ManyToManyField(User, blank=True, related_name='business_roles')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['tenant', 'name'], name='accounts_local_role_name')]


class ChatChannel(models.Model):
    """一个由管理台配置的消息渠道及其独立接入身份。"""
    client = models.OneToOneField(IntegrationClient, on_delete=models.PROTECT)
    bot_id = models.CharField(max_length=128, unique=True)
    bot_secret = models.TextField(editable=False)
    client_secret = models.TextField(editable=False)
    access_mode = models.CharField(max_length=12, default='platform')
    allowed_users = models.JSONField(default=list, blank=True)
    revision = models.PositiveIntegerField(default=1)
    connection_state = models.CharField(max_length=20, default='connecting')
    reported_at = models.DateTimeField(null=True, blank=True)


class ChannelDelivery(models.Model):
    """渠道投递收件箱；业务聊天记录仍由 AgentConversation 保存。"""
    channel = models.ForeignKey(ChatChannel, on_delete=models.CASCADE)
    message_id = models.CharField(max_length=256)
    sender = models.CharField(max_length=128)
    encrypted_payload = models.TextField(editable=False)
    encrypted_answer = models.TextField(blank=True, editable=False)
    conversation_id = models.UUIDField(null=True, blank=True)
    stream_id = models.CharField(max_length=32)
    status = models.CharField(max_length=20, default='pending')
    attempts = models.PositiveIntegerField(default=0)
    error_code = models.CharField(max_length=64, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    next_attempt_at = models.DateTimeField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['channel', 'message_id'], name='accounts_channel_message')]
        indexes = [models.Index(fields=['channel', 'status', 'next_attempt_at'], name='accounts_delivery_pending'),
                   models.Index(fields=['channel', 'sender', 'received_at', 'id'], name='accounts_delivery_order')]
