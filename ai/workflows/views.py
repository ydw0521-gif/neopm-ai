from django.db import IntegrityError, transaction
from django.db.models import Q
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from ai.errors import AIError
from ai.models import BusinessConnection, DataSource, ScenarioSetting, ScenarioExecution
from ai.services import get_task
from ai.strict_serializers import StrictSerializer
from ai.views import AIView, response
from . import client, importer, services
from .data import connection_for


class ConnectionInput(StrictSerializer):
    name = serializers.CharField(max_length=100)
    data_source_id = serializers.IntegerField(min_value=1)
    base_url = serializers.CharField(max_length=500, allow_blank=True, required=False, default='')
    verify_path = serializers.CharField(max_length=300, required=False, default='/api/token/verify')
    is_enabled = serializers.BooleanField(required=False, default=True)
    revision = serializers.IntegerField(min_value=1, required=False)

    def validate_base_url(self, value):
        if value:
            client.endpoint(value)
        return value.rstrip('/')

    def validate_verify_path(self, value):
        return client.relative_path(value)


def allowed_sources(tenant_id):
    from accounts.models import IdentityTenantBinding
    condition = Q(tenant_id=tenant_id)
    binding = IdentityTenantBinding.objects.select_related('source').filter(tenant_id=tenant_id, is_active=True,
        source__is_active=True, source__is_deleted=False).first()
    if binding and binding.source.data_source_id:
        condition |= Q(pk=binding.source.data_source_id, tenant_id=binding.source.owner_tenant_id)
    return DataSource.objects.filter(condition, is_enabled=True)


def connection_data(item):
    return {key: getattr(item, key) for key in ('id', 'name', 'data_source_id', 'base_url', 'verify_path', 'is_enabled', 'revision')}


class ConnectionsView(AIView):
    def get(self, request):
        self.admin()
        return response({'connections': [connection_data(c) for c in BusinessConnection.objects.filter(tenant_id=self.tenant_id)],
            'sources': list(allowed_sources(self.tenant_id).values('id', 'name'))})

    def post(self, request):
        self.admin()
        serializer = ConnectionInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = dict(serializer.validated_data)
        values.pop('revision', None)
        if not allowed_sources(self.tenant_id).filter(pk=values['data_source_id']).exists():
            raise ValidationError('请选择当前租户可用的数据源。')
        try:
            with transaction.atomic():
                item = BusinessConnection.objects.create(tenant_id=self.tenant_id, **values)
        except IntegrityError:
            raise AIError('business_connection_exists', '业务连接名称重复。', 409) from None
        return response(connection_data(item), 201)


class ConnectionView(AIView):
    def put(self, request, pk):
        self.admin()
        serializer = ConnectionInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = dict(serializer.validated_data)
        revision = values.pop('revision', None)
        if not allowed_sources(self.tenant_id).filter(pk=values['data_source_id']).exists():
            raise ValidationError('请选择当前租户可用的数据源。')
        try:
            with transaction.atomic():
                item = BusinessConnection.objects.select_for_update().filter(pk=pk, tenant_id=self.tenant_id).first()
                if item is None:
                    raise AIError('business_connection_unavailable', '业务连接不存在。', 404)
                if revision != item.revision:
                    raise AIError('business_config_changed', '业务连接已变更，请刷新后重试。', 409)
                for key, value in values.items():
                    setattr(item, key, value)
                item.revision += 1
                item.save()
        except IntegrityError:
            raise AIError('business_connection_exists', '业务连接名称重复。', 409) from None
        return response(connection_data(item))


class FormsView(AIView):
    def get(self, request):
        self.admin()
        try:
            pk = int(request.query_params.get('connection_id', ''))
        except (ValueError, TypeError):
            raise ValidationError('请选择业务连接。') from None
        return response(importer.catalog(connection_for(self.tenant_id, pk), self.tenant_id,
                                         platform_admin=request.user.is_superuser))


class ImportInput(StrictSerializer):
    connection_id = serializers.IntegerField(min_value=1)
    app_id = serializers.IntegerField(min_value=1)
    contract_category_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    scenario = serializers.CharField(max_length=50, required=False)


class ImportView(AIView):
    def post(self, request):
        self.admin()
        serializer = ImportInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        item = None
        if values.get('scenario'):
            item = ScenarioSetting.objects.filter(tenant_id=self.tenant_id, scenario=values['scenario']).first()
            if item is None:
                raise AIError('invalid_scenario', '场景不存在。', 404)
        candidate = importer.preview(connection_for(self.tenant_id, values['connection_id']), self.tenant_id,
                                     values['app_id'], values.get('contract_category_id'),
                                     platform_admin=request.user.is_superuser)
        if item:
            # 提取说明保留管理员补充；业务定义变化完整展示，不能静默覆盖。
            def retain_descriptions(previous, incoming):
                old = {f['key']: f for f in previous}
                for field in incoming:
                    if field['key'] in old:
                        field['description'] = old[field['key']].get('description', '')
                        if field.get('children'):
                            retain_descriptions(old[field['key']].get('children', []), field['children'])
            retain_descriptions(item.output_fields, candidate['output_fields'])
            candidate['workflow']['create_path'] = item.workflow.get('create_path', '')
        candidate['changes'] = importer.changes(item.output_fields if item else [], candidate['output_fields'])
        candidate['expected_version'] = item.version if item else None
        return response(candidate)


class ConfirmInput(StrictSerializer):
    fields = serializers.JSONField()
    execute = serializers.BooleanField(required=False, default=True)
    business_token = serializers.CharField(max_length=8192, required=False, allow_blank=True, trim_whitespace=False)


class ConfirmationView(AIView):
    def post(self, request, task_id):
        serializer = ConfirmInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        task = get_task(request.user, self.tenant_id, task_id)
        values = serializer.validated_data
        execution = services.confirm(task, request.user, values['fields'])
        if values['execute']:
            execution = services.execute(execution, request.user, values.get('business_token', ''))
        return response(services.execution_data(execution), 202 if execution.status == 'executing' else 200)


class ExecutionView(AIView):
    def get(self, request, task_id):
        task = get_task(request.user, self.tenant_id, task_id)
        execution = ScenarioExecution.objects.filter(task=task).first()
        if execution is None:
            return response({'task_id': str(task.pk), 'status': 'awaiting_confirmation'})
        return response(services.execution_data(execution))

    def post(self, request, task_id):
        class Input(StrictSerializer):
            business_token = serializers.CharField(max_length=8192, trim_whitespace=False)
        serializer = Input(data=request.data)
        serializer.is_valid(raise_exception=True)
        task = get_task(request.user, self.tenant_id, task_id)
        execution = ScenarioExecution.objects.filter(task=task).first()
        if execution is None:
            raise AIError('business_not_confirmed', '请先提交用户确认后的字段。', 409)
        execution = services.execute(execution, request.user, serializer.validated_data['business_token'])
        return response(services.execution_data(execution), 202 if execution.status == 'executing' else 200)
