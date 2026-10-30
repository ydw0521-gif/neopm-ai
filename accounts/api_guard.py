"""在认证及文件解析前限制 API 入口；只信任明确配置的反向代理。"""
import ipaddress
from django.conf import settings
from django.http import JsonResponse
from rest_framework.exceptions import APIException
from .rate_limits import consume


def client_ip(request):
    peer = request.META.get('REMOTE_ADDR', '')
    trusted = getattr(settings, 'API_TRUSTED_PROXIES', [])
    # 只有直连上游是受信代理时才逐跳剥离；默认忽略 X-Forwarded-For。
    def is_trusted(value):
        try:
            return any(ipaddress.ip_address(value) in ipaddress.ip_network(net) for net in trusted)
        except ValueError:
            return False
    if is_trusted(peer):
        hops = request.META.get('HTTP_X_FORWARDED_FOR', '').split(',') + [peer]
        for hop in reversed(hops):
            hop = hop.strip()
            if not is_trusted(hop):
                try:
                    return str(ipaddress.ip_address(hop))
                except ValueError:
                    return peer
    return peer


class APIGuard:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path_info.startswith('/api/'):
            return self.get_response(request)
        token_endpoint = request.path_info.startswith(('/api/auth/token/', '/api/integration/token/'))
        try:
            size = int(request.META.get('CONTENT_LENGTH') or 0)
        except ValueError:
            size = -1
        if size < 0 or size > (4096 if token_endpoint else settings.API_MAX_REQUEST_BYTES):
            return JsonResponse({'code': 'request_too_large', 'message': '请求正文超过大小限制。'}, status=413)
        ip = client_ip(request)
        policies = [('entry:global', settings.API_GLOBAL_PER_SECOND, 1),
                    ('entry:ip:' + ip, settings.API_IP_PER_MINUTE, 60)]
        if token_endpoint:
            policies.append(('token:ip:' + ip, settings.API_TOKEN_PER_MINUTE, 60))
        try:
            consume(policies)
        except APIException as error:
            response = JsonResponse({'result': '0', 'code': error.default_code, 'message': str(error.detail)}, status=error.status_code)
            if getattr(error, 'wait', None):
                response['Retry-After'] = str(error.wait)
            # 告警按 IP 去重，避免恶意流量通过日志再次放大资源消耗。
            from .system_auth import alert_once
            alert_once('entry:' + ip, 'security.entry_rate.failed', status=error.status_code)
            return response
        return self.get_response(request)
