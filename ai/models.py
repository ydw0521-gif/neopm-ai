import uuid

from django.db import models


class TenantRecord(models.Model):
    """为 AI 自有表提供租户标识及创建、更新时间。"""
    # 不继承原业务 BaseModel，避免迁移依赖及其管理器打印新增数据。
    tenant_id = models.PositiveBigIntegerField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class ModelConfiguration(TenantRecord):
    """保存各租户的模型服务配置、加密凭证和调用限制。"""
    name = models.CharField(max_length=100)
    protocol = models.CharField(max_length=40, default='chat_completions')
    base_url = models.URLField(max_length=500)
    model = models.CharField(max_length=120)  # 外部模型服务接受的模型标识。
    encrypted_api_key = models.TextField(blank=True)  # 仅存密文，查询接口不返回此字段。
    is_enabled = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)
    connect_timeout = models.PositiveIntegerField(default=10)
    response_timeout = models.PositiveIntegerField(default=120)
    max_output_tokens = models.PositiveIntegerField(default=2048)
    thinking_mode = models.CharField(max_length=12, default='default',
        choices=[('default', '服务默认'), ('disabled', '关闭'), ('enabled', '开启')])
    json_mode = models.BooleanField(default=False)  # 仅在服务明确支持 JSON Object 输出时启用。
    call_limit = models.PositiveIntegerField(default=1000)  # 配置生命周期内的调用尝试上限。
    calls_used = models.PositiveIntegerField(default=0)  # 含连接测试、失败调用和重试。
    max_concurrency = models.PositiveIntegerField(default=2)

    class Meta:
        db_table = 'ai_model_configuration'
        permissions = [('manage_ai', 'Can manage AI model and scenario configuration')]
        constraints = [models.UniqueConstraint(fields=['tenant_id', 'name'], name='ai_config_tenant_name')]

    def snapshot(self):
        """记录调用时的非敏感配置，便于追踪历史版本，不包含凭证。"""
        return {name: getattr(self, name) for name in
                ('id', 'name', 'protocol', 'base_url', 'model', 'revision', 'max_output_tokens',
                 'thinking_mode', 'json_mode', 'connect_timeout', 'response_timeout')}


class ScenarioSetting(TenantRecord):
    """将预置业务场景绑定到本租户的模型配置，并控制启停。"""
    scenario = models.CharField(max_length=50)
    configuration = models.ForeignKey(ModelConfiguration, on_delete=models.PROTECT)
    is_enabled = models.BooleanField(default=True)

    class Meta:
        db_table = 'ai_scenario_setting'
        constraints = [models.UniqueConstraint(fields=['tenant_id', 'scenario'], name='ai_scenario_tenant_code')]


class AnalysisTask(TenantRecord):
    """保存分析任务的输入快照、业务来源、执行状态和最终结果。"""
    PENDING, RUNNING, CANCELLING = 'pending', 'running', 'cancelling'
    SUCCEEDED, FAILED, CANCELLED, TIMED_OUT = 'succeeded', 'failed', 'cancelled', 'timed_out'
    TERMINAL = (SUCCEEDED, FAILED, CANCELLED, TIMED_OUT)
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner_id = models.PositiveBigIntegerField(db_index=True)
    scenario = models.CharField(max_length=50)
    scenario_version = models.PositiveIntegerField(default=1)
    configuration = models.ForeignKey(ModelConfiguration, on_delete=models.PROTECT)
    configuration_snapshot = models.JSONField(default=dict)
    source_type = models.CharField(max_length=40, blank=True)
    source_id = models.PositiveBigIntegerField(null=True, blank=True)
    parameters = models.JSONField(default=dict)
    encrypted_input = models.TextField(blank=True)  # 资料正文加密保存，按保留期限清理。
    input_hash = models.CharField(max_length=64)  # 检查同一幂等键的输入是否一致。
    idempotency_key = models.CharField(max_length=100)  # 防止重复提交创建多份任务。
    retry_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL)
    status = models.CharField(max_length=20, default=PENDING, db_index=True)
    stage = models.CharField(max_length=40, default='queued')
    error_code = models.CharField(max_length=60, blank=True)
    error_message = models.CharField(max_length=300, blank=True)
    result = models.JSONField(null=True, blank=True)
    sources = models.JSONField(default=list)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    deadline_at = models.DateTimeField(null=True)

    class Meta:
        db_table = 'ai_analysis_task'
        ordering = ['-created_at']
        constraints = [models.UniqueConstraint(
            fields=['tenant_id', 'owner_id', 'scenario', 'idempotency_key'], name='ai_task_idempotency')]


class CallAttempt(TenantRecord):
    """逐次记录模型调用状态及用量，不保存凭证或业务正文。"""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner_id = models.PositiveBigIntegerField()
    configuration = models.ForeignKey(ModelConfiguration, on_delete=models.PROTECT)
    task = models.ForeignKey(AnalysisTask, null=True, on_delete=models.SET_NULL, related_name='attempts')
    purpose = models.CharField(max_length=30, default='analysis')
    scenario = models.CharField(max_length=50, blank=True)  # 任务删除后仍可按场景统计用量。
    configuration_snapshot = models.JSONField(default=dict)
    status = models.CharField(max_length=20, default='running', db_index=True)
    error_code = models.CharField(max_length=60, blank=True)
    input_tokens = models.PositiveBigIntegerField(null=True)
    output_tokens = models.PositiveBigIntegerField(null=True)
    duration_ms = models.PositiveIntegerField(null=True)
    finished_at = models.DateTimeField(null=True)
    deadline_at = models.DateTimeField()

    class Meta:
        db_table = 'ai_call_attempt'
