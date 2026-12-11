"""AI 本地日志来源与同机 Docker 日志查询。"""
from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from .permissions import can_switch_tenant
from .source_models import DockerLogSource
from .views import OpsView

LOCAL = {'id': 'neopm-ai', 'name': 'AI 系统', 'backend': 'local', 'tenant_mode': 'ai'}


def systems_for(user):
    result = {LOCAL['id']: dict(LOCAL)}
    if can_switch_tenant(user):
        result.update((source.pk, source.system()) for source in DockerLogSource.objects.filter(is_enabled=True)
                      if source.pk != LOCAL['id'])
    return result


class CentralQuery(serializers.Serializer):
    system = serializers.RegexField(r'^[a-zA-Z0-9_.-]{1,80}$')
    q = serializers.CharField(required=False, allow_blank=True, max_length=200)
    level = serializers.ChoiceField(choices=['INFO', 'WARNING', 'ERROR', 'CRITICAL'], required=False)
    # Accepted for older clients; external log queries ignore category filters.
    category = serializers.ChoiceField(choices=['business', 'http', 'exchange', 'system'], required=False)
    service = serializers.RegexField(r'^[a-zA-Z0-9_.-]{1,80}$', required=False)
    request_id = serializers.UUIDField(required=False)
    task_id = serializers.UUIDField(required=False)
    problems = serializers.BooleanField(default=False)
    date_from = serializers.DateTimeField(required=False)
    date_to = serializers.DateTimeField(required=False)
    limit = serializers.IntegerField(required=False, min_value=1, max_value=200)
    page = serializers.IntegerField(default=1, min_value=1, max_value=10000)
    page_size = serializers.ChoiceField(choices=[50, 100, 200, 500], required=False)


class LogSystemsView(OpsView):
    def get(self, request):
        return Response({'result': '1', 'data': {'items': [
            {key: source[key] for key in ('id', 'name', 'backend', 'tenant_mode')}
            for source in systems_for(request.user).values()]}})


class CentralLogView(OpsView):
    def get(self, request):
        if not can_switch_tenant(request.user):
            raise PermissionDenied('查看其他系统日志需要统一运维权限。')
        query = CentralQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        values = query.validated_data
        values.pop('category', None)
        source = systems_for(request.user).get(values['system'])
        if not source or source['backend'] != 'docker':
            raise ValidationError('Docker 日志来源不存在或已停用。')
        # Freeze the upper bound so new logs do not push records between pages.
        end = min(values.get('date_to', timezone.now()), timezone.now())
        start = values.get('date_from', end - timedelta(hours=24))
        if start > end or end - start > timedelta(days=31):
            raise ValidationError('时间范围须按先后排列，单次查询最多 31 天。')
        from .docker_sources import DockerSourceError, read_docker
        size = int(values.get('page_size', values.get('limit', 200)))
        offset = (values['page'] - 1) * size
        try:
            result = read_docker(source, values, start, end, size, offset=offset)
        except DockerSourceError as error:
            return Response({'result': '0', 'message': str(error)}, status=503)
        return Response({'result': '1', 'data': {**result, 'limit': size,
            'page': values['page'], 'page_size': size,
            'system': source['id'], 'date_from': start, 'date_to': end}})
