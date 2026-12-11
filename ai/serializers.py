from rest_framework import serializers

from .models import AnalysisTask, ModelConfiguration, ScenarioSetting
from .provider import endpoint
from .scenarios import SCENARIOS
from .security import encrypt
from .strict_serializers import StrictSerializer
from .presentation import failure_info


class ConfigurationSerializer(serializers.ModelSerializer):
    """校验模型配置，接收明文凭证但只向前端返回掩码。"""
    api_key = serializers.CharField(write_only=True, required=False, max_length=2048, trim_whitespace=True)
    clear_api_key = serializers.BooleanField(write_only=True, required=False, default=False)
    api_key_mask = serializers.SerializerMethodField()
    has_api_key = serializers.SerializerMethodField()
    connect_timeout = serializers.IntegerField(min_value=1, max_value=60, required=False)
    response_timeout = serializers.IntegerField(min_value=1, max_value=300, required=False)
    max_output_tokens = serializers.IntegerField(min_value=128, max_value=16384, required=False)
    max_concurrency = serializers.IntegerField(min_value=1, max_value=64, required=False)
    call_limit = serializers.IntegerField(min_value=0, max_value=10000000, required=False)
    protocol = serializers.ChoiceField(choices=['chat_completions'], required=False)
    thinking_mode = serializers.ChoiceField(choices=['default', 'disabled', 'enabled'], required=False)

    class Meta:
        model = ModelConfiguration
        fields = ('id', 'name', 'protocol', 'base_url', 'model', 'api_key', 'clear_api_key', 'api_key_mask',
                  'has_api_key', 'is_enabled', 'revision', 'connect_timeout', 'response_timeout',
                  'max_output_tokens', 'thinking_mode', 'json_mode', 'call_limit', 'calls_used',
                  'max_concurrency', 'created_at', 'updated_at')
        fields += ('capabilities',)
        read_only_fields = ('revision', 'calls_used', 'created_at', 'updated_at')
        # 租户由后端赋值，租户内配置名称的唯一性由视图处理数据库约束异常。
        validators = []

    def get_api_key_mask(self, obj):
        """仅展示是否配置密钥，不暴露密钥内容或末尾字符。"""
        return '********' if obj.encrypted_api_key else ''

    def get_has_api_key(self, obj):
        return bool(obj.encrypted_api_key)

    def validate_base_url(self, value):
        """保存前校验当前租户已启用域名及 HTTPS 限制。"""
        endpoint(value, resolve=False, tenant_id=self.context.get('tenant_id'))
        return value.rstrip('/')

    def validate_api_key(self, value):
        if not value or '\n' in value or '\r' in value:
            raise serializers.ValidationError('API Key 不能为空或包含换行。')
        return value

    def validate(self, attrs):
        if attrs.get('clear_api_key') and attrs.get('api_key'):
            raise serializers.ValidationError('清除和替换密钥不能同时执行。')
        return attrs

    def validate_capabilities(self, value):
        flags = {'tools', 'tool_history', 'json_object', 'json_schema', 'thinking_enabled', 'thinking_disabled'}
        if not isinstance(value, dict) or set(value) - flags - {'context_chars'}:
            raise serializers.ValidationError('模型能力字段无效。')
        for key, item in value.items():
            if key == 'context_chars':
                if item is not None and (type(item) is not int or item <= 0):
                    raise serializers.ValidationError('上下文字符容量必须为正整数或 null。')
            elif item is not None and type(item) is not bool:
                raise serializers.ValidationError('能力声明必须为 true、false 或 null。')
        return value

    def secret(self, data):
        """处理密钥的替换和清除；界面回传的掩码不会覆盖原密钥。"""
        clear = data.pop('clear_api_key', False)
        value = data.pop('api_key', None)
        if clear:
            data['encrypted_api_key'] = ''
        elif value is not None and value != '********':
            data['encrypted_api_key'] = encrypt(value)
        elif value == '********' and self.instance is None:
            raise serializers.ValidationError('新配置需要真实密钥，不能使用掩码。')
        return data

    def create(self, validated_data):
        return super().create(self.secret(validated_data))

    def update(self, instance, validated_data):
        """更新配置时增加版本号，供后续调用保存配置快照。"""
        validated_data = self.secret(validated_data)
        validated_data['revision'] = instance.revision + 1
        return super().update(instance, validated_data)


class ScenarioSettingSerializer(serializers.ModelSerializer):
    """校验预置场景与模型配置的绑定参数。"""
    scenario = serializers.ChoiceField(choices=list(SCENARIOS))
    configuration_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)

    class Meta:
        model = ScenarioSetting
        fields = ('scenario', 'configuration_id', 'is_enabled')
        validators = []


SCENARIO_CODE_PATTERN = r'\A[a-z][a-z0-9_]{0,49}\Z'


class DefaultModelSerializer(StrictSerializer):
    configuration_id = serializers.IntegerField(min_value=1)
    fallback_configuration_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)


class OutputFieldSerializer(StrictSerializer):
    key = serializers.RegexField(SCENARIO_CODE_PATTERN)
    label = serializers.CharField(max_length=100)
    type = serializers.ChoiceField(choices=('string', 'number', 'integer', 'boolean', 'string_list', 'date', 'reference', 'object', 'object_list'))
    description = serializers.CharField(max_length=500, required=False, allow_blank=True, default='')
    required = serializers.BooleanField(required=False)
    target = serializers.RegexField(SCENARIO_CODE_PATTERN, required=False)
    reference = serializers.JSONField(required=False)
    choices = serializers.JSONField(required=False)
    children = serializers.JSONField(required=False)
    encoding = serializers.CharField(required=False)
    item_id = serializers.IntegerField(min_value=1, required=False)
    value_format = serializers.CharField(required=False)


class CustomScenarioSerializer(StrictSerializer):
    scenario = serializers.RegexField(SCENARIO_CODE_PATTERN, required=False)
    name = serializers.CharField(max_length=100)
    instruction = serializers.CharField(max_length=2000, allow_blank=True, required=False, default='')
    output_fields = OutputFieldSerializer(many=True, min_length=1)
    is_enabled = serializers.BooleanField(required=False, default=True)
    workflow = serializers.JSONField(required=False)
    expected_version = serializers.IntegerField(min_value=1, required=False)

    def validate_scenario(self, value):
        if value in SCENARIOS or value == 'business_agent':
            raise serializers.ValidationError('场景标识已由系统保留。')
        return value

    def validate_output_fields(self, fields):
        from .workflows.schema import field_definitions
        return field_definitions(fields)

    def validate(self, attrs):
        current = self.context.get('instance')
        workflow = attrs.get('workflow', current.workflow if current else {})
        if workflow:
            from .workflows.services import workflow_config
            attrs['workflow'] = workflow_config(workflow, self.context['tenant_id'],
                attrs.get('output_fields', current.output_fields if current else []),
                platform_admin=self.context.get('platform_admin', False))
        elif 'workflow' in attrs and attrs['workflow'] != {}:
            raise serializers.ValidationError('业务配置必须是对象。')
        return attrs


class TaskCreateSerializer(serializers.Serializer):
    """校验分析输入、日期范围及幂等键，不接收客户端指定的身份。"""
    scenario = serializers.RegexField(SCENARIO_CODE_PATTERN)
    configuration_id = serializers.IntegerField(min_value=1, required=False)
    idempotency_key = serializers.CharField(max_length=100)
    source_type = serializers.ChoiceField(choices=['track_project', 'contract'], required=False)
    source_id = serializers.IntegerField(min_value=1, required=False)
    text = serializers.CharField(required=False, allow_blank=True, max_length=30000)
    attachment_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, max_length=5)
    attachment_paths = serializers.ListField(child=serializers.CharField(max_length=1024, trim_whitespace=False),
                                             required=False, max_length=5)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)

    def validate(self, attrs):
        if bool(attrs.get('source_type')) != bool(attrs.get('source_id')):
            raise serializers.ValidationError('业务对象类型和 ID 必须一起提供。')
        if attrs.get('date_from') and attrs.get('date_to') and attrs['date_from'] > attrs['date_to']:
            raise serializers.ValidationError('开始日期不能晚于结束日期。')
        return attrs


class TaskSerializer(serializers.ModelSerializer):
    """只读展示任务状态和结果，不输出加密输入或模型密钥。"""
    failure_info = serializers.SerializerMethodField()
    scenario_name = serializers.SerializerMethodField()
    output_fields = serializers.SerializerMethodField()
    original_configuration_id = serializers.IntegerField(source='configuration_id', read_only=True)
    actual_configuration_id = serializers.SerializerMethodField()
    used_fallback = serializers.SerializerMethodField()
    fallback_reason = serializers.SerializerMethodField()

    def get_actual_configuration_id(self, obj):
        return obj.configuration_snapshot.get('id') if obj.status == AnalysisTask.SUCCEEDED else None

    def get_used_fallback(self, obj):
        return obj.status == AnalysisTask.SUCCEEDED and obj.execution_state.get('switched') is True

    def get_fallback_reason(self, obj):
        return obj.execution_state.get('reason', '') if self.get_used_fallback(obj) else ''

    def get_output_fields(self, obj):
        return obj.scenario_snapshot.get('schema', [])

    def get_failure_info(self, obj):
        return failure_info(obj)

    def get_scenario_name(self, obj):
        # 场景名由后端唯一决定；历史任务可能指向已下线场景，回落码值而不是留空。
        return obj.scenario_snapshot.get('name') or SCENARIOS.get(obj.scenario, {}).get('name') or obj.scenario

    class Meta:
        model = AnalysisTask
        fields = ('id', 'scenario', 'scenario_name', 'scenario_version', 'output_fields', 'configuration_snapshot', 'source_type',
                  'source_id', 'parameters', 'status', 'stage', 'error_code', 'error_message', 'failure_info',
                  'result', 'sources', 'retry_of', 'created_at', 'started_at', 'finished_at')
        fields += ('original_configuration_id', 'actual_configuration_id', 'used_fallback', 'fallback_reason')
        read_only_fields = fields
