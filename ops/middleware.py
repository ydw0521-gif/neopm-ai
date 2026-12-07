"""记录 HTTP 阶段与后端生成的请求编号，不采集请求体或查询字符串。"""
import time
import uuid
from django.conf import settings
from .events import emit, log_context, uuid_value
from .exchanges import http_exchange


class RequestLogMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request_id = uuid_value(request.headers.get('X-Request-ID')) or str(uuid.uuid4())
        request.ops_request_id = request_id
        started = time.monotonic()
        with log_context(request_id=request_id, source='web') as context:
            response = self.get_response(request)
            from config.api_errors import normalize_response
            response = normalize_response(request, response)
            response['X-Request-ID'] = request_id
            # 查询自身不产生请求日志，避免自动刷新制造无限的新记录。
            if request.path_info.startswith('/api/ops/') and response.status_code < 400:
                return response
            user = getattr(request, 'user', None)
            if user and user.is_authenticated:
                context['actor_id'] = user.pk
                context['tenant_id'] = getattr(request, 'ops_tenant_id', None)
                if context['tenant_id'] is None:
                    field = user._meta.get_field(settings.AI_USER_TENANT_FIELD)
                    context['tenant_id'] = getattr(user, field.attname, None)
            match = getattr(request, 'resolver_match', None)
            diagnostics = {}
            try:
                exchange = http_exchange(request, response)
                if exchange:
                    diagnostics['exchange'] = exchange
            except Exception:
                # 诊断采集异常不能影响业务返回，也不能回显原始正文。
                pass
            route = match.route if match and match.route else 'unmatched'
            elapsed = int((time.monotonic() - started) * 1000)
            emit('http.completed', message=f'{request.method} /{route.lstrip(chr(47))} → {response.status_code} · {elapsed} ms', level='ERROR' if response.status_code >= 500 else 'WARNING' if response.status_code >= 400 else 'INFO',
                 method=request.method, route=route,
                 http_status=response.status_code, duration_ms=elapsed, **diagnostics)
        return response
