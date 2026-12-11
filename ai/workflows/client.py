"""原系统 JSON 接口调用。无重定向、无自动重试，不持久化用户凭证。"""
import http.client
import ipaddress
import json
import socket
from urllib.parse import urlsplit

from django.conf import settings
from rest_framework.exceptions import ValidationError

from ai.errors import AIError
from ai.provider import PinnedHTTPSConnection


def endpoint(value):
    if not isinstance(value, str) or any(ord(c) <= 32 or ord(c) == 127 for c in value):
        raise ValidationError('业务服务地址无效。')
    try:
        url = urlsplit(value)
        port = url.port or (443 if url.scheme == 'https' else 80)
    except (TypeError, ValueError):
        raise ValidationError('业务服务地址无效。') from None
    if (url.scheme not in ('https', 'http') or not url.hostname or url.username or url.password or url.query
            or url.fragment or (url.scheme == 'http' and not settings.DEBUG)):
        raise ValidationError('业务服务请使用 HTTPS 地址；HTTP 仅限本地调试模式。')
    return url, port


def relative_path(value):
    if not isinstance(value, str) or len(value) > 300 or not value.startswith('/') or value.startswith('//') or any(c in value for c in ('?', '#', '\\', '\r', '\n')):
        raise ValidationError('接口路径必须是以 / 开头的相对路径，不能包含查询参数。')
    if any(part in ('.', '..') for part in value.split('/')) or '%' in value or any(ord(c) <= 32 or ord(c) == 127 for c in value):
        raise ValidationError('接口路径不能包含跳转或编码片段。')
    return value


def call(connection, path, payload, token, tenant):
    url, port = endpoint(connection.base_url)
    relative_path(path)
    if not isinstance(token, str) or not token or len(token) > 8192 or any(c.isspace() for c in token):
        raise AIError('business_token_required', '请由接入方提供当前操作用户的原系统访问令牌。', 409)
    conn = None
    try:
        ips = sorted({info[4][0] for info in socket.getaddrinfo(url.hostname, port, type=socket.SOCK_STREAM)})
        if not ips or any(ipaddress.ip_address(ip).is_link_local or ipaddress.ip_address(ip).is_multicast
                          or ipaddress.ip_address(ip).is_unspecified for ip in ips):
            raise AIError('business_endpoint_invalid', '业务服务地址不可用。', 409)
        if url.scheme == 'https':
            conn = PinnedHTTPSConnection(url.hostname, port, ips[0], 15)
        else:
            conn = http.client.HTTPConnection(ips[0], port, timeout=15)
        conn.request('POST', url.path.rstrip('/') + path, body=json.dumps(payload, ensure_ascii=False, allow_nan=False).encode(),
                     headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token,
                              'Tenant-Id': str(tenant), 'Host': url.netloc})
        response = conn.getresponse()
        raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError()
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError()
        return response.status, body
    except AIError:
        raise
    except (OSError, http.client.HTTPException, ValueError, UnicodeError):
        raise AIError('business_result_unknown', '原系统响应未能确认，请核实业务结果；不会自动重试新增。', 409, unknown=True) from None
    finally:
        if conn:
            conn.close()
