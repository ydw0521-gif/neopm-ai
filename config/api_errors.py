"""统一 API 错误；HTTP 状态、认证及限流响应头由原处理器保留。"""
import json

from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler
from ai.errors import AIError
from ops.events import CONTEXT, emit

DEFAULTS = {
    400: ('invalid_parameter', '请求参数不正确。'),
    401: ('authentication_failed', '身份认证失败，请重新获取令牌。'),
    403: ('permission_denied', '无权访问此资源。'),
    404: ('resource_not_found', '资源不存在。'),
    405: ('method_not_allowed', '不支持此请求方法。'),
    413: ('request_too_large', '请求正文超过大小限制。'),
    415: ('unsupported_media_type', '不支持此请求内容类型。'),
    429: ('rate_limited', '请求过于频繁，请稍后重试。'),
    503: ('service_unavailable', '服务暂不可用。'),
}


def error_body(status, payload=None, request_id=None):
    if isinstance(payload, list):
        payload = {'details': {'non_field_errors': payload}}
    payload = payload if isinstance(payload, dict) else {}
    code, message = DEFAULTS.get(status, ('internal_error', 'AI 服务异常，请联系管理员。'))
    # 未知服务端错误不回显异常正文。
    known = payload.get('result') == '0' and isinstance(payload.get('code'), str)
    if status < 500 or known:
        code = payload.get('code', code)
        if code in ('throttled',):
            code = 'rate_limited'
        message = payload.get('message') or payload.get('detail') or message
        if not isinstance(message, str):
            message = DEFAULTS.get(status, ('', '请求失败。'))[1]
    details = payload.get('details')
    if details is None and status < 500:
        details = {key: value for key, value in payload.items()
                   if key not in ('result', 'code', 'message', 'client_msg', 'data', 'request_id', 'detail')}
    result = {'result': '0', 'code': code, 'message': message, 'client_msg': message,
              'data': None, 'request_id': request_id, 'details': details or {}}
    # 兼容既有客户端对 detail 的读取。
    if 'detail' in payload and status < 500:
        result['detail'] = payload['detail']
    return result


def exception_handler(exc, context):
    request_id = CONTEXT.get().get('request_id')
    if isinstance(exc, AIError):
        emit('api.rejected', level='WARNING', error_code=exc.code, http_status=exc.status)
        response = Response(error_body(exc.status, {'result': '0', 'code': exc.code, 'message': exc.message}, request_id), status=exc.status)
        if exc.status == 429:
            response['Retry-After'] = '5'
        return response
    response = drf_exception_handler(exc, context)
    if response is None:
        emit('api.unhandled', level='ERROR', exc=exc, error_code='internal_error')
        return Response(error_body(500, request_id=request_id), status=500)
    if response.status_code == 503 and isinstance(response.data, dict):
        response.data = {'result': '0', 'code': getattr(exc, 'default_code', 'service_unavailable'),
                         'message': str(exc.detail)}
    response.data = error_body(response.status_code, response.data, request_id)
    return response


def normalize_response(request, response):
    """覆盖中间件提前拒绝及 Django 404；令牌端点保留认证协议格式。"""
    if (not request.path_info.startswith('/api/') or response.status_code < 400
            or request.path_info == '/api/integration/token/'):
        return response
    payload = getattr(response, 'data', None)
    if payload is None and not response.streaming and response.get('Content-Type', '').startswith('application/json'):
        try:
            payload = json.loads(response.content)
        except (ValueError, UnicodeError):
            pass
    body = error_body(response.status_code, payload, request.ops_request_id)
    if hasattr(response, 'data'):
        response.data = body
    if not response.streaming:
        response.content = json.dumps(body, ensure_ascii=False).encode('utf-8')
        response['Content-Type'] = 'application/json; charset=utf-8'
        if response.has_header('Content-Length'):
            response['Content-Length'] = str(len(response.content))
    return response
