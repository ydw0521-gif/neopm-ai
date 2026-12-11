import logging
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import JSONParser, MultiPartParser, FormParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.renderers import JSONRenderer
from rest_framework.views import APIView
from .system_access import GatewayAuthentication, throttle_user

from ops.events import emit, update_context
from ops.exchanges import request_snapshot
from .conf import enabled
from .errors import AIError
from .identity import can_manage, tenant_for
from .models import AnalysisTask, CallAttempt, ModelConfiguration, ScenarioSetting, DefaultAnalysisModel
from .scenarios import SCENARIOS
from .serializers import (ConfigurationSerializer, CustomScenarioSerializer, DefaultModelSerializer,
                          ScenarioSettingSerializer, TaskCreateSerializer, TaskSerializer)
from .services import (cancel_task, create_task, ensure_enabled, get_task, invoke, retry_task, authorize_task,
                       default_configuration_id)


def response(data=None, status=200, **extra):
    """统一成功响应格式，与原系统的 result/message/data 约定保持一致。"""
    return Response({'result': '1', 'message': '成功', 'data': data, **extra}, status=status)


class AIView(APIView):
    """AI 接口基类，统一 JWT 认证、租户识别、管理权限和异常脱敏。"""
    authentication_classes = (GatewayAuthentication,)
    permission_classes = (IsAuthenticated,)
    parser_classes = (JSONParser, MultiPartParser, FormParser)
    renderer_classes = (JSONRenderer,)

    def initialize_request(self, request, *args, **kwargs):
        # 不信任原调试中间件注入的身份，AI 接口始终重新校验 JWT。
        for name in ('_force_auth_user', '_force_auth_token'):
            if hasattr(request, name):
                delattr(request, name)
        return super().initialize_request(request, *args, **kwargs)

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        throttle_user(request)
        self.tenant_id = tenant_for(request.user, request.headers.get('Tenant-Id'))
        request._request.ops_tenant_id = self.tenant_id
        update_context(tenant_id=self.tenant_id, actor_id=request.user.pk, task_id=kwargs.get('task_id'))

    def admin(self):
        if not can_manage(self.request.user):
            raise PermissionDenied('需要 AI 配置管理权限。')

    def finalize_response(self, request, response, *args, **kwargs):
        # 复用业务解析结果，避免为了日志提前消费 multipart 上传内容。
        if response.status_code != 429:
            request_snapshot(request)
        return super().finalize_response(request, response, *args, **kwargs)

    def handle_exception(self, exc):
        # 保留 DRF 对认证失败的 401/403 选择及 WWW-Authenticate 响应头。
        from config.api_errors import exception_handler
        if hasattr(exc, 'auth_header') or isinstance(exc, AIError):
            return exception_handler(exc, {'request': self.request, 'view': self})
        from rest_framework.exceptions import NotAuthenticated, AuthenticationFailed
        if isinstance(exc, (NotAuthenticated, AuthenticationFailed)):
            auth_header = self.get_authenticate_header(self.request)
            if auth_header:
                exc.auth_header = auth_header
            else:
                exc.status_code = 403
        return exception_handler(exc, {'request': self.request, 'view': self})


class IndexView(AIView):
    """提供模块启用状态、使用说明和接口入口。"""
    def get(self, request):
        return response({'enabled': enabled(), 'can_manage': can_manage(request.user),
                         'can_manage_knowledge': request.user.is_superuser or request.user.has_perm('ai.manage_knowledge'),
                         'notice': '分析所需的文本将发送至配置的外部模型服务；仅解析文字，不分析图片。DOCX 仅含正文文字，结果需人工核对。',
                         'business_connected': False, 'protocols': ['chat_completions'], 'file_types': ['txt', 'pdf', 'docx'],
                         'endpoints': ['configurations/', 'scenarios/', 'tasks/', 'usage/']})


class ConfigurationListView(AIView):
    """管理员查询或新增当前租户的模型配置。"""
    def get(self, request):
        self.admin()
        configs = ModelConfiguration.objects.filter(tenant_id=self.tenant_id, protocol='chat_completions').order_by('pk')
        return response(ConfigurationSerializer(configs, many=True).data)

    def post(self, request):
        self.admin()
        serializer = ConfigurationSerializer(data=request.data, context={'tenant_id': self.tenant_id})
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                serializer.save(tenant_id=self.tenant_id)
        except IntegrityError:
            raise ValidationError('同一租户的配置名称不能重复。') from None
        emit('configuration.created', message='模型配置已创建', configuration_id=serializer.instance.pk)
        return response(serializer.data, 201)


class ConfigurationDetailView(AIView):
    """管理员查看或更新单个模型配置，更新时锁定配置记录。"""
    def configuration(self, pk, lock=False):
        """在当前租户范围内读取配置，需要修改时取得行锁。"""
        self.admin()
        queryset = ModelConfiguration.objects.filter(tenant_id=self.tenant_id, pk=pk, protocol='chat_completions')
        obj = (queryset.select_for_update() if lock else queryset).first()
        if obj is None:
            raise AIError('configuration_unavailable', '配置不存在或无权访问。', 404)
        return obj

    def get(self, request, pk):
        return response(ConfigurationSerializer(self.configuration(pk)).data)

    def patch(self, request, pk):
        try:
            with transaction.atomic():
                serializer = ConfigurationSerializer(self.configuration(pk, lock=True), data=request.data, partial=True, context={'tenant_id': self.tenant_id})
                serializer.is_valid(raise_exception=True)
                serializer.save()
        except IntegrityError:
            raise ValidationError('同一租户的配置名称不能重复。') from None
        emit('configuration.updated', message='模型配置已更新', configuration_id=serializer.instance.pk)
        return response(serializer.data)


logger = logging.getLogger(__name__)


class ConfigurationTestView(ConfigurationDetailView):
    """使用固定的最小测试内容验证连接，不发送业务资料。"""
    def post(self, request, pk):
        configuration = self.configuration(pk)
        logger.info('开始测试模型连接：%s', configuration.model, extra={'fields': {'configuration_id': pk, 'model': configuration.model}})
        from . import circuit
        lease = circuit.claim(self.tenant_id, pk)
        succeeded = False
        try:
            invoke(pk, self.tenant_id, request.user.pk,
                   [{'role': 'user', 'content': 'Return a JSON object {"ok": true}.'}], purpose='connection_test', probe=bool(lease))
            succeeded = True
        finally:
            circuit.finish(self.tenant_id, pk, lease, succeeded)
        logger.info('模型连接测试通过：%s', configuration.model, extra={'fields': {'configuration_id': pk, 'model': configuration.model}})
        return response({'connected': True, 'notice': '连接测试已计入调用次数，可能产生费用。'})


class DefaultModelView(AIView):
    def get(self, request):
        self.admin()
        binding = DefaultAnalysisModel.objects.filter(tenant_id=self.tenant_id).first()
        return response({'configuration_id': binding.configuration_id if binding else None,
                         'fallback_configuration_id': binding.fallback_configuration_id if binding else None})

    def put(self, request):
        self.admin()
        serializer = DefaultModelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        configuration_id = serializer.validated_data['configuration_id']
        if not ModelConfiguration.objects.filter(tenant_id=self.tenant_id, pk=configuration_id,
                protocol='chat_completions', is_enabled=True).exclude(encrypted_api_key='').exists():
            raise AIError('configuration_unavailable', '请选择本租户已启用且配置密钥的文本模型。')
        with transaction.atomic():
            binding = DefaultAnalysisModel.objects.select_for_update().filter(tenant_id=self.tenant_id).first()
            fallback_id = serializer.validated_data.get('fallback_configuration_id', binding.fallback_configuration_id if binding else None)
            if fallback_id == configuration_id:
                if 'fallback_configuration_id' in serializer.validated_data:
                    raise AIError('invalid_fallback', '主模型和备用模型不能相同。')
                fallback_id = None
            if fallback_id is not None and not ModelConfiguration.objects.filter(tenant_id=self.tenant_id,
                    pk=fallback_id, protocol='chat_completions', is_enabled=True).exclude(encrypted_api_key='').exists():
                raise AIError('invalid_fallback', '请选择本租户已启用且配置密钥的备用文本模型。')
            DefaultAnalysisModel.objects.update_or_create(tenant_id=self.tenant_id,
                defaults={'configuration_id': configuration_id, 'fallback_configuration_id': fallback_id})
        return response({'configuration_id': configuration_id, 'fallback_configuration_id': fallback_id})


def scenario_entry(code, definition, setting=None, default_id=None):
    return {'code': code, 'name': definition['name'], 'version': definition['version'],
            'object_types': definition['object_types'], 'output_schema': definition['schema'],
            'is_enabled': setting.is_enabled if setting else True,
            'configuration_id': default_id or (setting.configuration_id if setting else None),
            'custom': code not in SCENARIOS, 'instruction': definition['instruction'] if code not in SCENARIOS else '',
            'workflow': definition.get('workflow', {})}


class ScenarioListView(AIView):
    """列出当前租户可用的场景，并提供管理员配置入口。"""
    def get(self, request):
        settings = {item.scenario: item for item in ScenarioSetting.objects.filter(tenant_id=self.tenant_id)}
        default_id = default_configuration_id(self.tenant_id)
        data = []
        for code, definition in SCENARIOS.items():
            if definition.get('backend_only') and request.query_params.get('include_backend_only') != 'true':
                continue
            data.append(scenario_entry(code, definition, settings.get(code), default_id))
        data.extend(scenario_entry(item.scenario, item.definition(), item, default_id)
                    for item in settings.values() if item.scenario not in SCENARIOS and item.name)
        return response(data)

    def post(self, request):
        self.admin()
        serializer = CustomScenarioSerializer(data=request.data,
            context={'tenant_id': self.tenant_id, 'platform_admin': request.user.is_superuser})
        serializer.is_valid(raise_exception=True)
        if 'scenario' not in serializer.validated_data:
            raise ValidationError({'scenario': ['请输入场景标识。']})
        serializer.validated_data.pop('expected_version', None)
        try:
            with transaction.atomic():
                item = ScenarioSetting.objects.create(
                    tenant_id=self.tenant_id, **serializer.validated_data)
        except IntegrityError:
            raise AIError('scenario_exists', '当前租户已有同名场景标识。', 409) from None
        emit('scenario.created', message='自定义场景已创建', scenario=item.scenario)
        return response(scenario_entry(item.scenario, item.definition(), item, default_configuration_id(self.tenant_id)), 201)

    def put(self, request):
        self.admin()
        serializer = ScenarioSettingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        code = data.pop('scenario')
        configuration_id = data.get('configuration_id')
        if configuration_id and not ModelConfiguration.objects.filter(tenant_id=self.tenant_id,
                pk=configuration_id, protocol='chat_completions').exists():
            raise AIError('configuration_unavailable', '配置不存在或无权访问。', 404)
        item, _ = ScenarioSetting.objects.update_or_create(tenant_id=self.tenant_id, scenario=code, defaults=data)
        emit('scenario.updated', message='内置场景设置已更新', scenario=item.scenario)
        return response(ScenarioSettingSerializer(item).data)


class CustomScenarioView(AIView):
    def delete(self, request, code):
        self.admin()
        if code in SCENARIOS:
            raise ValidationError('内置场景不能删除，可在场景设置中停用。')
        with transaction.atomic():
            item = ScenarioSetting.objects.select_for_update().filter(
                tenant_id=self.tenant_id, scenario=code).exclude(name='').first()
            if item is None:
                raise AIError('invalid_scenario', '自定义场景不存在。', 404)
            item.delete()
        emit('scenario.deleted', message='自定义场景已删除', scenario=code)
        return response()

    def patch(self, request, code):
        self.admin()
        with transaction.atomic():
            item = ScenarioSetting.objects.select_for_update().filter(
                tenant_id=self.tenant_id, scenario=code).exclude(name='').first()
            if item is None:
                raise AIError('invalid_scenario', '自定义场景不存在。', 404)
            serializer = CustomScenarioSerializer(data=request.data, partial=True,
                context={'tenant_id': self.tenant_id, 'instance': item, 'platform_admin': request.user.is_superuser})
            serializer.is_valid(raise_exception=True)
            changes = serializer.validated_data
            expected = changes.pop('expected_version', None)
            if (item.workflow and expected is None) or (expected is not None and expected != item.version):
                raise AIError('scenario_changed', '场景已变更，请刷新后重新编辑。', 409)
            if 'scenario' in changes:
                raise ValidationError({'scenario': ['场景标识创建后不可修改。']})
            if any(getattr(item, key) != value for key, value in changes.items() if key != 'is_enabled'):
                item.version += 1
            for key, value in changes.items():
                setattr(item, key, value)
            item.save()
        emit('scenario.updated', message='自定义场景已更新', scenario=item.scenario)
        return response(scenario_entry(item.scenario, item.definition(), item, default_configuration_id(self.tenant_id)))


class TaskListView(AIView):
    """提交分析任务，或分页查看当前用户仍有权限访问的历史任务。"""
    def get(self, request):
        try:
            page = max(1, int(request.query_params.get('page', 1)))
            size = min(100, max(1, int(request.query_params.get('size', 20))))
        except (ValueError, TypeError):
            raise ValidationError('分页参数无效。') from None
        queryset = AnalysisTask.objects.filter(tenant_id=self.tenant_id, owner_id=request.user.pk)
        # 先复核资料权限再分页和计数，权限已收回的历史任务不出现在列表中。
        authorized = []
        for task in queryset.defer('encrypted_input', 'result').iterator():
            try:
                authorize_task(task, request.user, self.tenant_id)
                authorized.append(task)
            except (AIError, PermissionDenied):
                continue
        return response(TaskSerializer(authorized[(page - 1) * size:page * size], many=True).data,
                        total_count=len(authorized))

    def post(self, request):
        ensure_enabled()
        serializer = TaskCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uploads = request.FILES.getlist('files')
        task, created = create_task(request.user, self.tenant_id, serializer.validated_data, uploads)
        task.refresh_from_db()
        return response(TaskSerializer(task).data, 202 if created else 200)


class TaskDetailView(AIView):
    """查询任务结果或删除已终止任务，不允许直接删除活动任务。"""
    def get(self, request, task_id):
        return response(TaskSerializer(get_task(request.user, self.tenant_id, task_id)).data)

    def delete(self, request, task_id):
        task = get_task(request.user, self.tenant_id, task_id)
        with transaction.atomic():
            task = AnalysisTask.objects.select_for_update().get(pk=task.pk)
            if task.status not in AnalysisTask.TERMINAL:
                raise AIError('task_active', '请先取消活动任务，完成后再删除。', 409)
            if hasattr(task, 'business_execution'):
                raise AIError('business_execution_exists', '任务已有业务确认记录，请保留用于核对执行结果。', 409)
            deleted_id, scenario = str(task.pk), task.scenario
            task.delete()
        logger.info('已删除分析任务 %s', deleted_id, extra={'fields': {'task_id': deleted_id, 'scenario': scenario}})
        return response({'deleted': True})


class TaskCancelView(AIView):
    """接收创建者的取消请求，交由任务服务处理状态转换。"""
    def post(self, request, task_id):
        task = get_task(request.user, self.tenant_id, task_id)
        return response(TaskSerializer(cancel_task(task)).data)


class TaskRetryView(AIView):
    """校验新的幂等键，并为可重试任务创建独立重试记录。"""
    def post(self, request, task_id):
        task = get_task(request.user, self.tenant_id, task_id)
        key = request.data.get('idempotency_key')
        if not isinstance(key, str) or not key.strip() or len(key) > 100:
            raise ValidationError('请提供新的幂等键（不超过 100 个字符）。')
        retried, created = retry_task(task, request.user, self.tenant_id, key)
        retried.refresh_from_db()
        return response(TaskSerializer(retried).data, 202 if created else 200)


class UsageView(AIView):
    """按授权范围统计调用及 Token，缺失用量标记未知而不是零。"""
    def get(self, request):
        queryset = CallAttempt.objects.filter(tenant_id=self.tenant_id)
        if not can_manage(request.user):
            queryset = queryset.filter(owner_id=request.user.pk)
        params = TaskCreateSerializer().fields
        for key, lookup in (('date_from', 'created_at__date__gte'), ('date_to', 'created_at__date__lte')):
            if key in request.query_params:
                queryset = queryset.filter(**{lookup: params[key].run_validation(request.query_params[key])})
        if 'configuration_id' in request.query_params:
            queryset = queryset.filter(configuration_id=params['configuration_id'].run_validation(request.query_params['configuration_id']))
        if 'scenario' in request.query_params:
            code = params['scenario'].run_validation(request.query_params['scenario'])
            queryset = queryset.filter(scenario=code)
        counts = queryset.aggregate(calls=Count('pk'), input_tokens=Sum('input_tokens'), output_tokens=Sum('output_tokens'))
        counts['unknown_usage_calls'] = queryset.filter(Q(input_tokens__isnull=True) | Q(output_tokens__isnull=True)).count()
        counts['by_status'] = list(queryset.values('status').annotate(calls=Count('pk')).order_by('status'))
        counts['by_configuration'] = list(queryset.values('configuration_id').annotate(calls=Count('pk')).order_by('configuration_id'))
        counts['by_scenario'] = list(queryset.values('scenario').annotate(calls=Count('pk')).order_by('scenario'))
        counts['by_user'] = list(queryset.values('owner_id').annotate(calls=Count('pk')).order_by('owner_id'))
        return response(counts)
