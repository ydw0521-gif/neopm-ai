"""集中日志只读适配：来源、Loki 空间和查询语法均由服务端控制。"""
import json
import re
from datetime import datetime, timedelta, timezone as dt_timezone
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from .exchanges import capture_exchange, clean_text
from .permissions import can_switch_tenant
from .views import OpsView

TOKEN = re.compile(r'[a-zA-Z0-9_.-]{1,80}\Z')
MAX_RESPONSE = 4 * 1024 * 1024
LOCAL = {'id': 'neopm-ai', 'name': 'AI 系统', 'backend': 'local', 'tenant_mode': 'ai'}


def systems_for(user):
    """普通日志账号只看原有 AI 日志，跨系统日志须具备统一运维权限。"""
    result = {LOCAL['id']: dict(LOCAL)}
    if not can_switch_tenant(user):
        return result
    raw = getattr(settings, 'OPS_LOG_SYSTEMS', '[]')
    try:
        entries = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(entries, list) or len(entries) > 20:
            raise ValueError()
        seen = set()
        for entry in entries:
            key = entry['id']
            if not TOKEN.fullmatch(key) or key in seen or not TOKEN.fullmatch(entry['loki_tenant']):
                raise ValueError()
            seen.add(key)
            mode = entry.get('tenant_mode', 'independent')
            if mode not in ('ai', 'independent') or (mode == 'ai' and key != LOCAL['id']):
                raise ValueError()
            result[key] = {'id': key, 'name': str(entry.get('name', key))[:80], 'backend': 'loki',
                'loki_tenant': entry['loki_tenant'], 'tenant_mode': mode}
    except (ValueError, KeyError, TypeError):
        raise ImproperlyConfigured('集中日志来源配置无效。') from None
    from .source_models import DockerLogSource, FileLogSource
    for source in FileLogSource.objects.filter(is_enabled=True):
        if source.pk not in result:
            result[source.pk] = source.system()
    for source in DockerLogSource.objects.filter(is_enabled=True):
        if source.pk not in result:
            result[source.pk] = source.system()
    return result


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_loki(params, tenant):
    """仅访问部署方固定地址，禁用代理和跳转，限制响应与等待时间。"""
    base = str(getattr(settings, 'OPS_LOKI_URL', '')).rstrip('/')
    parsed = urlsplit(base)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path:
        raise ImproperlyConfigured('请配置 Loki 内网服务地址。')
    request = Request(base + '/loki/api/v1/query_range?' + urlencode(params),
        headers={'Accept': 'application/json', 'X-Scope-OrgID': tenant})
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=10) as response:
        body = response.read(MAX_RESPONSE + 1)
    if len(body) > MAX_RESPONSE:
        raise ValueError('response_too_large')
    result = json.loads(body)
    if result.get('status') != 'success' or result.get('data', {}).get('resultType') != 'streams':
        raise ValueError('invalid_response')
    return result['data']['result']


class CentralQuery(serializers.Serializer):
    system = serializers.RegexField(r'^[a-zA-Z0-9_.-]{1,80}$')
    q = serializers.CharField(required=False, allow_blank=True, max_length=200)
    level = serializers.ChoiceField(choices=['INFO', 'WARNING', 'ERROR', 'CRITICAL'], required=False)
    category = serializers.ChoiceField(choices=['business', 'http', 'exchange', 'system'], required=False)
    service = serializers.RegexField(r'^[a-zA-Z0-9_.-]{1,80}$', required=False)
    request_id = serializers.UUIDField(required=False)
    task_id = serializers.UUIDField(required=False)
    problems = serializers.BooleanField(default=False)
    hide_reads = serializers.BooleanField(default=False)
    scope = serializers.ChoiceField(choices=['tenant', 'all', 'system'], default='tenant')
    date_from = serializers.DateTimeField(required=False)
    date_to = serializers.DateTimeField(required=False)
    limit = serializers.IntegerField(default=100, min_value=1, max_value=200)


def literal(value):
    # JSON 字符串转义兼容 LogQL，引号、反斜线和换行不能变成查询操作符。
    return json.dumps(str(value), ensure_ascii=False)


def build_query(system, values, tenant_id):
    query = '{system=' + literal(system['id'])
    if values.get('service'):
        query += ',service_name=' + literal(values['service'])
    query += '}'
    if values.get('q'):
        query += ' |= ' + literal(values['q'])
    filters = []
    if system['tenant_mode'] == 'ai':
        if values['scope'] == 'tenant':
            filters.append('tenant_id=' + literal(tenant_id))
        elif values['scope'] == 'system':
            filters.append('tenant_id=""')
    for field in ('level', 'category', 'request_id', 'task_id'):
        if values.get(field):
            filters.append(field + '=' + literal(values[field]))
    if values['problems']:
        filters.append('level=~"WARNING|ERROR|CRITICAL"')
    if filters:
        query += ' | json | __error__="" | ' + ' | '.join(filters)
    # 仅隐藏 AI 系统的快速成功查询；异常、慢请求、非 JSON 行及业务事件保留。
    # 精确追踪不隐藏任何关联请求。过滤发生在 Loki limit 之前。
    if system['tenant_mode'] == 'ai' and values.get('hide_reads') and not values.get('request_id') and not values.get('task_id'):
        if not filters:
            query += ' | json'
        read_routes = r'/?(api/ai/(configurations/|configurations/<int:pk>/|scenarios/|tasks/|tasks/<uuid:task_id>/|usage/)|api/auth/me/|health/|api/ops/.*)'
        query += ' | (' + ' or '.join([
            '__error__!=""', 'event_code!="http.completed"', 'level!="INFO"',
            'metadata_method!="GET"', 'metadata_http_status!~"[23][0-9]{2}"',
            'metadata_duration_ms!~"[0-9]{1,3}"', 'metadata_route!~' + literal(read_routes)]) + ')'
    return query


def event_data(timestamp, line, labels, system):
    """外部记录只用于展示，绝不导入 AI 数据表或当作 AI 租户资料。"""
    if not str(timestamp).isdigit() or len(str(timestamp)) > 20 or not isinstance(line, str):
        raise ValueError('invalid_log')
    stamp = int(timestamp)
    seconds, nanos = divmod(stamp, 10 ** 9)
    created = datetime.fromtimestamp(seconds, dt_timezone.utc).replace(microsecond=nanos // 1000).isoformat()
    text = clean_text(line[:262144])
    try:
        payload = json.loads(text)
        if not isinstance(payload, dict):
            payload = {'message': text}
    except ValueError:
        payload = {'message': text, 'category': 'system'}
    # 复用现有脱敏与限长规则；授权、Cookie、Key 及思考内容不能出现在页面。
    safe = capture_exchange(response={'body': payload})['response']['body']
    safe = safe if isinstance(safe, dict) else {'message': str(safe)}
    metadata = safe.get('metadata') if isinstance(safe.get('metadata'), dict) else {}
    def short(key, fallback='', maximum=500):
        value = safe.get(key, metadata.get(key, fallback))
        return str(value)[:maximum] if value is not None else fallback
    return {'timestamp': str(timestamp), 'created_at': created, 'system': system['id'],
        'service': clean_text(str(labels.get('service_name', '未标注')))[:100],
        'level': short('level', 'INFO', 16), 'category': short('category', 'system', 30),
        'step_label': short('step_label', '系统运行', 100), 'event_code': short('event_code', '', 100),
        'message': short('message', text), 'request_id': short('request_id', '', 80),
        'task_id': short('task_id', '', 80), 'payload': safe}


class LogSystemsView(OpsView):
    def get(self, request):
        systems = systems_for(request.user)
        return Response({'result': '1', 'data': {'items': [
            {key: value for key, value in system.items() if key in ('id', 'name', 'backend', 'tenant_mode')} for system in systems.values()]}})


class CentralLogView(OpsView):
    def get(self, request):
        if not can_switch_tenant(request.user):
            raise PermissionDenied('查看其他系统日志需要统一运维权限。')
        query = CentralQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        values = query.validated_data
        system = systems_for(request.user).get(values['system'])
        if not system or system['backend'] not in ('loki', 'file', 'docker'):
            raise ValidationError('日志系统不存在或未接入集中日志。')
        end = values.get('date_to', timezone.now())
        start = values.get('date_from', end - timedelta(hours=24))
        if start > end or end - start > timedelta(days=31):
            raise ValidationError('时间范围须按先后排列，单次查询最多 31 天。')
        if system['backend'] in ('file', 'docker'):
            from .file_sources import FileSourceError, read_files
            from .docker_sources import DockerSourceError, read_docker
            reader = read_docker if system['backend'] == 'docker' else read_files
            try:
                result = reader(system, values, start, end, values['limit'])
            except (FileSourceError, DockerSourceError) as error:
                return Response({'result': '0', 'message': str(error)}, status=503)
            return Response({'result': '1', 'data': {**result, 'limit': values['limit'],
                'system': system['id'], 'date_from': start, 'date_to': end}})
        epoch = datetime(1970, 1, 1, tzinfo=dt_timezone.utc)
        def ns(value):
            delta = value - epoch
            return str((delta.days * 86400 + delta.seconds) * 10 ** 9 + delta.microseconds * 1000)
        params = {'query': build_query(system, values, self.tenant_id), 'start': ns(start), 'end': ns(end),
            'direction': 'backward', 'limit': values['limit'] + 1}
        try:
            streams = fetch_loki(params, system['loki_tenant'])
            if not isinstance(streams, list):
                raise ValueError('invalid_streams')
            items = []
            for stream in streams:
                labels = stream['stream']
                # 固定空间之外再校验标签，防止错误采集配置把另一系统混进页面。
                if labels.get('system') != system['id']:
                    continue
                for timestamp, line, *_ in stream['values']:
                    items.append(event_data(timestamp, line, labels, system))
            items.sort(key=lambda item: int(item['timestamp']), reverse=True)
        except Exception:
            # 不把内网地址、服务响应正文或底层异常交给浏览器。
            return Response({'result': '0', 'message': '集中日志暂时无法读取，请检查 Loki、采集器和该系统的日志配置。'}, status=503)
        return Response({'result': '1', 'data': {'items': items[:values['limit']],
            'has_more': len(items) > values['limit'], 'limit': values['limit'], 'system': system['id'],
            'date_from': start, 'date_to': end}})
