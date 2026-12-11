"""请求/响应诊断快照：统一脱敏、限长，禁止采集凭证与思考正文。"""
import json
import math
import re
from itertools import islice
from collections.abc import Mapping
from django.conf import settings
from django.core.files.uploadedfile import UploadedFile

REDACTED = '[已脱敏]'
OMITTED = '[未采集]'
SENSITIVE = {'authorization', 'proxyauthorization', 'cookie', 'setcookie', 'password', 'passwd',
    'pwd', 'apikey', 'encryptedapikey', 'secret', 'secretkey', 'clientsecret', 'access', 'refresh',
    'token', 'accesstoken', 'refreshtoken', 'idtoken', 'djangosecretkey', 'aiencryptionkey', 'credential',
    'xapikey', 'xauthtoken', 'csrftoken', 'sessionid', 'privatekey', 'signingkey', 'encryptionkey'}
HIDDEN = {'reasoning', 'reasoningcontent', 'reasoningdetails', 'thinking'}
BEARER = re.compile(r'(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+')
JWT = re.compile(r'\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+')
KEY = re.compile(r'\bsk-[A-Za-z0-9_-]{8,}')
ASSIGNMENT = re.compile(r'''(?i)(\b(?:api[_ -]?key|password|passwd|client[_ -]?secret|access[_ -]?token|refresh[_ -]?token|token|secret)\b["']?\s*[:=]\s*["']?)([^\s,"';}&]+)''')
URL_CREDENTIALS = re.compile(r'(?i)(https?://)[^\s/@]+@')


def normalized(value):
    return re.sub('[^a-z0-9]', '', str(value).lower())


def secret_key(key):
    name = normalized(key)
    return name in SENSITIVE or name.endswith(('password', 'apikey', 'accesstoken', 'refreshtoken', 'clientsecret'))


def clean_text(value, secrets=()):
    # 已知模型密钥优先替换，避免服务商把它嵌在错误消息等普通文本里。
    for secret in sorted(secrets, key=len, reverse=True):
        if isinstance(secret, str) and secret:
            value = value.replace(secret, REDACTED)
    value = BEARER.sub('Bearer ' + REDACTED, value)
    value = JWT.sub(REDACTED, value)
    value = KEY.sub(REDACTED, value)
    value = URL_CREDENTIALS.sub(lambda match: match.group(1) + REDACTED + '@', value)
    return ASSIGNMENT.sub(lambda match: match.group(1) + REDACTED, value)


def capture_exchange(*, request=None, response=None, error=None, secrets=()):
    """正文可由部署设置关闭；超限时保留预览和明确截断标记。"""
    limit = max(4096, min(int(getattr(settings, 'OPS_LOG_PAYLOAD_MAX_BYTES', 65536)), 262144))
    include_body = getattr(settings, 'OPS_LOG_CAPTURE_CONTENT', True)
    remaining, nodes, truncated = limit // 2, 0, False
    known = {value for value in secrets if isinstance(value, str) and value}

    def gather(value, depth=0):
        if depth > 8:
            return
        if isinstance(value, Mapping):
            entries = value.lists() if hasattr(value, 'lists') else value.items()
            for key, child in islice(entries, 100):
                if secret_key(key):
                    for secret in child if isinstance(child, (list, tuple)) else [child]:
                        if isinstance(secret, str) and secret:
                            known.add(secret)
                elif not secret_key(key):
                    gather(child, depth + 1)
        elif isinstance(value, (list, tuple)):
            for child in value[:50]:
                gather(child, depth + 1)

    source = {key: value for key, value in [('request', request), ('response', response), ('error', error)] if value is not None}
    gather(source)

    def visit(value, depth=0):
        nonlocal remaining, nodes, truncated
        nodes += 1
        if nodes > 600 or depth > 12 or remaining <= 0:
            truncated = True
            return '[内容已截断]'
        if isinstance(value, UploadedFile):
            return visit({'file_name': value.name, 'size': value.size, 'content_type': value.content_type}, depth + 1)
        if isinstance(value, Mapping):
            result = {}
            # QueryDict 保留重复字段；上传对象只展示元数据，不读取文件流。
            entries = value.lists() if hasattr(value, 'lists') else value.items()
            for index, (key, child) in enumerate(entries):
                if index >= 50 or nodes > 600 or remaining <= 0:
                    truncated = True
                    result['_truncated'] = True
                    break
                key = clean_text(str(key), known)[:120]
                remaining -= len(key.encode('utf-8')) + 8
                name = normalized(key)
                if secret_key(key):
                    result[key] = REDACTED
                elif name in HIDDEN and (name != 'thinking' or isinstance(child, (str, list))):
                    result[key] = OMITTED
                elif key == 'body' and not include_body:
                    result[key] = '[部署配置已关闭正文采集]'
                else:
                    result[key] = visit(child, depth + 1)
            return result
        if isinstance(value, (list, tuple)):
            result = []
            for child in value[:50]:
                if remaining <= 0 or nodes > 600:
                    break
                result.append(visit(child, depth + 1))
            if len(result) < len(value):
                truncated = True
                result.append('[后续条目已截断]')
            return result
        if isinstance(value, str):
            text = clean_text(value, known)
            encoded = text.encode('utf-8', errors='replace')
            allowed = min(remaining, 32768)
            remaining -= min(len(encoded), allowed)
            if len(encoded) > allowed:
                truncated = True
                return encoded[:allowed].decode('utf-8', errors='ignore') + '…[内容已截断]'
            return text
        if value is None or type(value) in (bool, int):
            remaining -= 24
            return value
        if type(value) is float and math.isfinite(value):
            remaining -= 24
            return value
        return '[不支持展示的类型]'

    result = visit(source)
    result['capture'] = {'body_enabled': include_body, 'truncated': truncated, 'limit_bytes': limit}
    # 对 JSON 转义膨胀同样限长，极端结构保留地址与状态，丢弃正文。
    if len(json.dumps(result, ensure_ascii=False).encode('utf-8')) > limit:
        for side in ('request', 'response'):
            if isinstance(result.get(side), dict):
                result[side]['body'] = '[序列化超过上限，正文已截断]'
        result['capture']['truncated'] = True
        if len(json.dumps(result, ensure_ascii=False).encode('utf-8')) > limit:
            result = {side: {key: result[side][key] for key in ('method', 'url', 'status') if key in result[side]}
                      for side in ('request', 'response') if isinstance(result.get(side), dict)} | {
                'capture': {'body_enabled': include_body, 'truncated': True, 'limit_bytes': limit},
                'note': '结构超过采集上限，仅保留请求地址与状态'}
    return result


def request_snapshot(request):
    """AIView 完成解析后采集，请求解析失败不二次读取原始上传流。"""
    raw = request._request
    if not getattr(raw, 'ops_tenant_id', None):
        return
    try:
        raw.ops_body = request.data
    except Exception:
        raw.ops_body = {'note': '请求正文解析失败，未采集原始内容'}


def http_exchange(request, response):
    """仅采集 AI 业务 API；认证接口与日志查询本身不采集正文。"""
    if not request.path_info.startswith('/api/ai/'):
        return None
    headers = {key: request.headers[key] for key in ('Content-Type', 'Accept', 'Tenant-Id') if key in request.headers}
    payload = getattr(request, 'ops_body', None)
    authorized = bool(getattr(request, 'ops_tenant_id', None))
    outgoing = {'method': request.method, 'url': request.path_info, 'headers': headers,
                'query': request.GET if authorized else '[未通过身份/租户校验]'}
    if payload is not None:
        outgoing['body'] = payload
    incoming = {'status': response.status_code, 'headers': {key: response[key] for key in ('Content-Type', 'X-Request-ID') if response.has_header(key)}}
    if authorized and hasattr(response, 'data'):
        incoming['body'] = response.data
    elif response.status_code >= 400:
        incoming['body'] = '[未授权或非结构化响应，未采集正文]'
    if request.path_info.startswith('/api/ai/contracts/'):
        # 合同提取可能涉及银行账户和付款条款，只记录接口、状态和追踪上下文。
        outgoing['body'] = '[合同填单正文不采集]'
        incoming['body'] = '[合同填单正文不采集]'
    if request.path_info.startswith(('/api/ai/tasks/', '/api/ai/workflow/', '/api/ai/agent/', '/api/ai/knowledge/', '/api/ai/insights/',
                                     '/api/integration/identity-sources/')):
        # 模型任务、聊天和召回结果只记录接口元数据；正文仍按原业务规则持久化。
        outgoing.pop('query', None)
        outgoing['body'] = OMITTED
        incoming['body'] = OMITTED
    return capture_exchange(request=outgoing, response=incoming)
