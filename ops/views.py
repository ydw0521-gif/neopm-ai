"""运维日志只读查询，搜索作用于完整筛选范围而非当前页。"""
from datetime import timedelta
from django.apps import apps
from django.conf import settings
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from ai.identity import tenant_for
from .models import RuntimeLog
from .permissions import can_switch_tenant, can_view_logs
from .events import emit, update_context
from .flow import STEPS, describe


class LogQuery(serializers.Serializer):
    q = serializers.CharField(required=False, max_length=200, allow_blank=True)
    level = serializers.ChoiceField(choices=['INFO', 'WARNING', 'ERROR', 'CRITICAL'], required=False)
    source = serializers.ChoiceField(choices=['web', 'worker', 'model', 'system', 'maintenance'], required=False)
    scope = serializers.ChoiceField(choices=['tenant', 'all', 'system'], default='tenant')
    tenant_id = serializers.IntegerField(min_value=1, required=False)
    request_id = serializers.UUIDField(required=False)
    task_id = serializers.UUIDField(required=False)
    date_from = serializers.DateTimeField(required=False)
    date_to = serializers.DateTimeField(required=False)
    page = serializers.IntegerField(min_value=1, max_value=10000, default=1)
    page_size = serializers.ChoiceField(choices=[20, 50, 100], default=50)
    category = serializers.ChoiceField(choices=['all', 'business', 'http', 'exchange', 'system'], default='all')
    problems = serializers.BooleanField(default=False)
    order = serializers.ChoiceField(choices=['asc', 'desc'], default='desc')
    include_preparation = serializers.BooleanField(default=False)


class SafeOpsView(APIView):
    def handle_exception(self, exc):
        try:
            return super().handle_exception(exc)
        except Exception as error:
            emit('api.unhandled', level='ERROR', exc=error, error_code='internal_error')
            return Response({'result': '0', 'message': '运行日志服务暂时不可用。'}, status=500)


class OpsView(SafeOpsView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        self.tenant_id = tenant_for(request.user, request.headers.get('Tenant-Id'))
        request._request.ops_tenant_id = self.tenant_id
        update_context(tenant_id=self.tenant_id, actor_id=request.user.pk)
        if not can_view_logs(request.user):
            raise PermissionDenied('需要运行日志查看权限。')

    def scope(self, queryset, scope='tenant', tenant_id=None):
        """跨租户上下文另需授权，前端筛选不能扩大普通账号范围。"""
        if scope != 'tenant':
            if not can_switch_tenant(self.request.user):
                raise PermissionDenied('需要跨租户运维权限。')
            return queryset.filter(tenant_id__isnull=True) if scope == 'system' else queryset
        tenant_id = tenant_id or self.tenant_id
        if tenant_id != self.tenant_id and not can_switch_tenant(self.request.user):
            raise PermissionDenied('无权查看该租户的日志。')
        return queryset.filter(tenant_id=tenant_id)


def log_data(record, detail=False):
    result = {name: getattr(record, name) for name in ('id', 'created_at', 'level', 'source', 'event_code',
        'message', 'tenant_id', 'actor_id', 'request_id', 'task_id', 'error_code', 'process_id', 'component', 'metadata')}
    metadata = dict(record.metadata)
    exchange = metadata.pop('exchange', None)
    result['metadata'] = metadata
    flow = describe(record.event_code, metadata)
    result.update({key: flow[key] for key in ('category', 'step', 'step_label')})
    result['description'] = record.message or flow['description']
    result['system'] = metadata.get('system', 'neopm-ai')
    result['service'] = metadata.get('service', '未标注服务')
    outgoing = (exchange or {}).get('request', {})
    result['request_summary'] = ('%s %s' % (outgoing.get('method', metadata.get('method', '')),
        outgoing.get('url', metadata.get('route', '')))).strip()
    result['has_exchange'] = bool(exchange)
    if detail:
        result['stack'] = record.stack
        result['exchange'] = exchange
        # 同次模型调用的请求与响应分开产生，详情按 attempt_id 合并；重试不串联。
        attempt = metadata.get('attempt_id')
        if record.source == 'model' and attempt:
            peers = RuntimeLog.objects.filter(tenant_id=record.tenant_id, metadata__attempt_id=attempt,
                created_at__gte=record.created_at - timedelta(days=1), created_at__lte=record.created_at + timedelta(days=1)).order_by('created_at')
            combined = {}
            for peer in peers[:20]:
                snapshot = peer.metadata.get('exchange', {})
                for side in ('request', 'response', 'error', 'capture'):
                    if isinstance(snapshot.get(side), dict):
                        previous = combined.get(side, {})
                        combined[side] = {**previous, **snapshot[side]}
                        if side == 'capture':
                            combined[side]['truncated'] = previous.get('truncated', False) or snapshot[side].get('truncated', False)
            if combined:
                result['exchange'] = combined
    return result


class LogListView(OpsView):
    def get(self, request):
        query = LogQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        values = query.validated_data
        end = values.get('date_to', timezone.now())
        start = values.get('date_from', end - timedelta(hours=24))
        if start > end or end - start > timedelta(days=31):
            raise ValidationError('时间范围须按先后排列，单次查询最多 31 天。')
        queryset = self.scope(RuntimeLog.objects.filter(created_at__gte=start, created_at__lte=end),
                              values['scope'], values.get('tenant_id'))
        category = values['category']
        business = Q(event_code__in=list(STEPS))
        http = Q(event_code__startswith='http.')
        exchange = Q(event_code__in=['model.request', 'model.response', 'model.output'])
        if category != 'all':
            queryset = queryset.filter({'business': business, 'http': http, 'exchange': exchange, 'system': ~(business | http | exchange)}[category])
        if values['problems']:
            queryset = queryset.filter(level__in=['WARNING', 'ERROR', 'CRITICAL'])
        if values.get('task_id'):
            task_scope = Q(task_id=values['task_id'])
            if values['include_preparation']:
                # 任务创建前的解析阶段尚无任务号；仅关联同租户、同创建请求的无任务事件。
                anchors = self.scope(RuntimeLog.objects.filter(task_id=values['task_id'], event_code='task.created', request_id__isnull=False),
                    values['scope'], values.get('tenant_id'))
                for tenant, request_id in anchors.values_list('tenant_id', 'request_id').distinct()[:20]:
                    task_scope |= Q(tenant_id=tenant, request_id=request_id, task_id__isnull=True)
            queryset = queryset.filter(task_scope)
        for key in ('level', 'source', 'request_id'):
            if values.get(key):
                queryset = queryset.filter(**{key: values[key]})
        if values.get('q'):
            queryset = queryset.filter(search_text__icontains=values['q'])
        counts = {row['level']: row['count'] for row in queryset.order_by().values('level').annotate(count=Count('id'))}
        page, size = values['page'], int(values['page_size'])
        total = sum(counts.values())
        queryset = queryset.order_by('created_at', 'id') if values['order'] == 'asc' else queryset.order_by('-created_at', '-id')
        records = list(queryset[(page - 1) * size:page * size])
        tenant_ids = {record.tenant_id for record in records if record.tenant_id}
        Tenant = apps.get_model(settings.AI_TENANT_MODEL)
        names = dict(Tenant.objects.filter(pk__in=tenant_ids).values_list('pk', 'name'))
        items = [dict(log_data(record), tenant_name=names.get(record.tenant_id, '系统' if record.tenant_id is None else '历史租户')) for record in records]
        return Response({'result': '1', 'data': {'items': items, 'total': total, 'page': page,
            'page_size': size, 'counts': counts, 'date_from': start, 'date_to': end,
            'retention_days': settings.OPS_LOG_RETENTION_DAYS}})


class LogDetailView(OpsView):
    def get(self, request, pk):
        record = RuntimeLog.objects.filter(pk=pk).first()
        if record is None or (record.tenant_id != self.tenant_id and not can_switch_tenant(request.user)):
            return Response({'result': '0', 'message': '日志不存在或无权访问。'}, status=404)
        return Response({'result': '1', 'data': log_data(record, detail=True)})


class TenantListView(SafeOpsView):
    """只供有跨租户授权的账号获取切换选项，不开放用户或凭证信息。"""
    def get(self, request):
        tenant_for(request.user, request.headers.get('Tenant-Id'))
        if not can_switch_tenant(request.user):
            raise PermissionDenied('需要跨租户运维权限。')
        query = request.query_params.get('q', '').strip()
        if len(query) > 100:
            raise ValidationError('租户检索文本过长。')
        Tenant = apps.get_model(settings.AI_TENANT_MODEL)
        queryset = Tenant.objects.all().order_by('pk')
        if query:
            conditions = Q(name__icontains=query) | Q(identity_binding__external_tenant_id__icontains=query)
            if query.isdigit():
                conditions |= Q(pk=int(query))
            queryset = queryset.filter(conditions)
        items = [{'id': row['id'], 'name': row['name'], 'is_active': row['is_active'],
            'external_tenant_id': row['identity_binding__external_tenant_id']}
            for row in queryset.values('id', 'name', 'is_active', 'identity_binding__external_tenant_id')[:100]]
        return Response({'result': '1', 'data': {'items': items,
            'has_more': queryset.count() > 100}})
