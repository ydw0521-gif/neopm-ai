"""通过 HTTPS 调用通用 Chat Completions 接口，限制地址、响应大小和超时。"""
import http.client
import ipaddress
import json
import socket
import ssl
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from ops.events import emit
from .conf import integer, option
from .errors import AIError


def endpoint(base_url, resolve=True, tenant_id=None):
    """校验域名白名单和公网解析结果，构造实际请求地址。"""
    try:
        url = urlsplit(base_url)
        port = url.port or 443
    except ValueError:
        raise AIError('invalid_endpoint', '模型服务地址无效。') from None
    from .model_hosts import is_allowed
    if (url.scheme != 'https' or not url.hostname or url.username or url.password
            or url.query or url.fragment or port != 443 or not is_allowed(url.hostname.lower(), tenant_id)):
        raise AIError('invalid_endpoint', '请使用已启用服务域名的 HTTPS 443 地址；可在页面“服务域名管理”中添加域名。')
    if not resolve:
        return url.hostname, port, None, url.path.rstrip('/') + '/chat/completions'
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(url.hostname, port, type=socket.SOCK_STREAM)}
        if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses):
            raise AIError('invalid_endpoint', '模型地址必须解析到公网地址。')
    except (socket.gaierror, ValueError):
        raise AIError('network_unavailable', '无法解析模型服务地址。', 503, request_sent=False) from None
    return url.hostname, port, sorted(addresses)[0], url.path.rstrip('/') + '/chat/completions'


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """固定连接已校验的 IP，同时保留原域名的 TLS 证书校验。"""
    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self.resolved_ip = ip

    def connect(self):
        # 避免校验后重新解析域名，将连接切换到未授权地址。
        raw = socket.create_connection((self.resolved_ip, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def parse_retry_after(headers, now=None):
    """仅解析最早重试等待时间；上限由调用方决定，不在这里截短。"""
    value = next((value for key, value in (headers or {}).items()
                  if key.lower() == 'retry-after'), None)
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        # 超长整数也是不可等待的响应头，不让解析异常影响错误分类。
        return int(value) if len(value) <= 10 else float('inf')
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        delay = date.timestamp() - (time.time() if now is None else now)
        return delay if delay > 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def provider_error(status, body, headers=None):
    """将服务商错误映射为固定提示，并标明是否可重试或计费结果未知。"""
    error = body.get('error', {}) if isinstance(body, dict) else {}
    code = error.get('code') if isinstance(error, dict) else None
    if code in ('insufficient_quota', 'insufficient_balance', 'quota_exceeded'):
        return AIError('provider_quota', '模型服务额度或余额不足。', 503)
    if status == 401:
        return AIError('invalid_api_key', '模型服务凭证无效。', 503)
    if status == 403:
        return AIError('provider_permission', '模型服务权限不足。', 503)
    if status == 404:
        return AIError('model_unavailable', '模型或服务接口不存在。', 503)
    if status == 429:
        return AIError('rate_limited', '模型服务限流，请稍后重试。', 503, retryable=True,
                       retry_after=parse_retry_after(headers))
    message = '模型服务返回错误，请检查配置或稍后重试。'
    if status >= 500:
        message = '模型服务异常，请求可能已处理或计费，请检查后再决定是否重试。'
    return AIError('provider_error', message, 503,
                   unknown=status >= 500)


def request_payload(configuration, messages):
    """按显式配置添加可选参数，普通兼容服务仍使用原有基础请求。"""
    payload = {'model': configuration.model, 'messages': messages, 'temperature': 0,
               'max_tokens': configuration.max_output_tokens, 'stream': False}
    thinking = getattr(configuration, 'thinking_mode', 'default')
    if thinking in ('disabled', 'enabled'):
        payload['thinking'] = {'type': thinking}
    if getattr(configuration, 'json_mode', False):
        payload['response_format'] = {'type': 'json_object'}
    return payload


def response_content(body):
    """区分截断、思考无答案、空答案和结构错误，并保留有效用量。"""
    raw_usage = body.get('usage') if isinstance(body, dict) else None

    def tokens(name):
        value = raw_usage.get(name) if isinstance(raw_usage, dict) else None
        return value if type(value) is int and 0 <= value <= 10 ** 12 else None

    usage = {'input_tokens': tokens('prompt_tokens'), 'output_tokens': tokens('completion_tokens')}
    try:
        choice = body['choices'][0]
        message = choice['message']
        content = message['content']
        finish_reason = choice.get('finish_reason')
    except (KeyError, IndexError, TypeError):
        raise AIError('invalid_response', '模型响应结构不兼容，无法读取最终答案。', 502, usage=usage) from None
    # 供应商可把任意文本放进结束原因，日志只接受协议枚举，避免间接回显业务正文。
    logged_reason = finish_reason if finish_reason in ('stop', 'length', 'content_filter', 'tool_calls', 'function_call') else 'unknown'
    emit('model.output', message='读取模型最终答案', source='model', finish_reason=logged_reason,
         content_chars=len(content) if isinstance(content, str) else 0,
         reasoning_chars=len(message.get('reasoning_content') or '') if isinstance(message.get('reasoning_content'), str) else 0, **usage)
    if finish_reason == 'length':
        raise AIError('output_truncated', '模型达到输出上限，未返回完整答案。请提高最大输出 Token；支持思考开关的模型可关闭思考模式后重试。', 502, usage=usage)
    if finish_reason in ('content_filter', 'tool_calls', 'function_call'):
        raise AIError('invalid_response', '模型未正常返回最终文本，当前分析不接受过滤结果或工具调用。', 502, usage=usage)
    if not isinstance(content, str):
        raise AIError('invalid_response', '模型最终答案不是文本，返回结构不兼容。', 502, usage=usage)
    if not content.strip():
        if message.get('reasoning_content'):
            # 思考正文不是结果，不将其作为答案展示或保存。
            raise AIError('reasoning_only', '模型只返回思考内容，没有最终答案。请调整思考模式或提高输出上限后重试。', 502, usage=usage)
        raise AIError('empty_response', '模型未返回最终答案，请检查模型配置后人工重试。', 502, usage=usage)
    return content, usage


def tool_response(body):
    """解析 Agent 的工具调用轮次，普通分析仍使用严格文本解析。"""
    raw = body.get('usage') if isinstance(body, dict) else None
    usage = {target: (raw.get(source) if isinstance(raw, dict) and type(raw.get(source)) is int
                       and 0 <= raw[source] <= 10 ** 12 else None)
             for target, source in (('input_tokens', 'prompt_tokens'), ('output_tokens', 'completion_tokens'))}
    try:
        choice = body['choices'][0]
        message = choice['message']
        calls = message.get('tool_calls') or []
        if choice.get('finish_reason') in ('length', 'content_filter', 'function_call'):
            raise ValueError()
        if message.get('role', 'assistant') != 'assistant' or not isinstance(calls, list) or len(calls) > 8:
            raise ValueError()
        seen = set()
        for call in calls:
            if (not isinstance(call, dict) or call.get('type') != 'function'
                    or not isinstance(call.get('id'), str) or not 1 <= len(call['id']) <= 200
                    or call['id'] in seen or not isinstance(call.get('function'), dict)
                    or not isinstance(call['function'].get('name'), str)
                    or not isinstance(call['function'].get('arguments'), str)
                    or len(call['function']['arguments']) > 30000):
                raise ValueError()
            seen.add(call['id'])
        content = message.get('content')
        if content is not None and not isinstance(content, str):
            raise ValueError()
        if not calls and (not isinstance(content, str) or not content.strip()):
            raise ValueError()
        # 思考内容只在当前工具调用循环中续传，不作为回答或会话历史持久化。
        return {'content': content, 'tool_calls': calls,
                'reasoning_content': message.get('reasoning_content') if isinstance(message.get('reasoning_content'), str) else None}, usage
    except (KeyError, IndexError, TypeError, ValueError):
        raise AIError('invalid_agent_response', '模型未返回有效答案或工具调用，请检查模型是否支持工具调用及输出上限。', 502, usage=usage) from None


def complete(configuration, api_key, messages, tools=None):
    """发送一次模型请求，校验响应结构并提取正文及 Token 用量。"""
    # 只记录安全元数据，DNS/连接失败也能追踪，不采集业务输入正文。
    host, port, _, path = endpoint(configuration.base_url, resolve=False, tenant_id=getattr(configuration, 'tenant_id', None))
    outgoing = request_payload(configuration, messages)
    if tools is not None:
        # Agent 轮次需要自然语言及工具调用，不能强制全部返回 JSON Object。
        outgoing.pop('response_format', None)
        if tools:
            outgoing.update(tools=tools, tool_choice='auto')
    emit('model.request', message='开始模型请求', source='model', model=configuration.model)
    host, port, ip, path = endpoint(configuration.base_url, tenant_id=getattr(configuration, 'tenant_id', None))
    conn = PinnedHTTPSConnection(host, port, ip, configuration.connect_timeout)
    transmitted = False
    started = time.monotonic()
    try:
        conn.connect()
        transport_socket = conn.sock
        transport_socket.settimeout(configuration.response_timeout)
        payload = json.dumps(outgoing, ensure_ascii=False).encode('utf-8')
        transmitted = True  # 即使只发出部分请求，服务商是否处理及计费也可能未知。
        conn.request('POST', path, body=payload, headers={
            'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json',
            'Accept': 'application/json',
        })
        response = conn.getresponse()
        chunks, size = [], 0
        maximum = integer('MAX_RESPONSE_BYTES', 2 * 1024 * 1024)
        while True:
            remaining = configuration.response_timeout - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError
            transport_socket.settimeout(remaining)
            chunk = response.read1(min(65536, maximum - size + 1))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > maximum:
                raise AIError('invalid_response', '模型响应超过长度限制。', 502)
        raw_body = b''.join(chunks)
        emit('model.response', source='model', level='INFO' if response.status == 200 else 'ERROR',
             model=configuration.model, http_status=response.status, duration_ms=int((time.monotonic()-started)*1000))
        try:
            body = json.loads(raw_body)
        except (ValueError, UnicodeError):
            if not 200 <= response.status < 300:
                raise provider_error(response.status, {}, dict(response.getheaders())) from None
            raise AIError('invalid_response', '模型响应不是有效 JSON。', 502) from None
        if response.status != 200:
            raise provider_error(response.status, body, dict(response.getheaders()))
        return tool_response(body) if tools is not None else response_content(body)
    except (TimeoutError, socket.timeout):
        raise AIError('provider_timeout', '模型调用超时，已发送的请求可能已经计费。', 504,
                      unknown=transmitted, request_sent=transmitted) from None
    except (OSError, http.client.HTTPException):
        raise AIError('network_unavailable', '模型连接失败；已发送的请求结果可能未知。', 503,
                      unknown=transmitted, request_sent=transmitted) from None
    finally:
        conn.close()


def embedding_content(body, count, dimensions):
    """严格核对向量序号、维度、有限数值和用量，拒绝部分成功。"""
    from .knowledge.index import validate_vectors
    raw_usage = body.get('usage') if isinstance(body, dict) else None
    raw_usage = raw_usage if isinstance(raw_usage, dict) else {}
    tokens = raw_usage.get('prompt_tokens', raw_usage.get('total_tokens'))
    usage = {'input_tokens': tokens if type(tokens) is int and 0 <= tokens <= 10**12 else None, 'output_tokens': 0}
    try:
        rows = body['data']
        if not isinstance(rows, list) or len(rows) != count:
            raise ValueError()
        ordered = {}
        for row in rows:
            position = row['index']
            if type(position) is not int or position in ordered or not 0 <= position < count:
                raise ValueError()
            ordered[position] = row['embedding']
        vectors = validate_vectors([ordered[i] for i in range(count)], count, dimensions)
        return vectors, usage
    except AIError as error:
        error.usage = usage
        raise
    except (KeyError, TypeError, ValueError):
        raise AIError('invalid_embedding', 'Embedding 响应结构或序号无效。', 502, usage=usage) from None


def embed(configuration, api_key, payload):
    """复用白名单、固定 IP、TLS 和响应上限；日志不采集文档及向量正文。"""
    texts, dimensions = payload['input'], payload['dimensions']
    if (not isinstance(texts, list) or not 1 <= len(texts) <= 32 or
        any(not isinstance(text, str) or not 1 <= len(text) <= 1000 for text in texts) or
        type(dimensions) is not int or not 1 <= dimensions <= 4096):
        raise AIError('invalid_embedding_input', '向量化输入或维度超出限制。')
    host, port, ip, path = endpoint(configuration.base_url, tenant_id=getattr(configuration, 'tenant_id', None))
    path = path.removesuffix('/chat/completions') + '/embeddings'
    conn = PinnedHTTPSConnection(host, port, ip, configuration.connect_timeout)
    transmitted, started = False, time.monotonic()
    try:
        conn.connect()
        transport = conn.sock
        transport.settimeout(configuration.response_timeout)
        outgoing = {'model': configuration.model, 'input': texts, 'dimensions': dimensions, 'encoding_format': 'float'}
        transmitted = True
        conn.request('POST', path, body=json.dumps(outgoing, ensure_ascii=False).encode('utf-8'), headers={
            'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json', 'Accept': 'application/json'})
        response = conn.getresponse()
        pieces, size = [], 0
        maximum = integer('MAX_RESPONSE_BYTES', 2*1024*1024)
        while True:
            remaining = configuration.response_timeout - (time.monotonic()-started)
            if remaining <= 0:
                raise TimeoutError()
            transport.settimeout(remaining)
            part = response.read1(min(65536, maximum-size+1))
            if not part:
                break
            size += len(part)
            if size > maximum:
                raise AIError('invalid_embedding', 'Embedding 响应超过大小限制。', 502)
            pieces.append(part)
        try:
            body = json.loads(b''.join(pieces))
        except (ValueError, UnicodeError):
            raise AIError('invalid_embedding', 'Embedding 响应不是有效 JSON。', 502) from None
        if response.status != 200:
            raise provider_error(response.status, body)
        return embedding_content(body, len(texts), dimensions)
    except (TimeoutError, socket.timeout):
        raise AIError('provider_timeout', 'Embedding 调用超时，请检查用量后再重试。', 504, unknown=transmitted) from None
    except (OSError, http.client.HTTPException):
        raise AIError('network_unavailable', 'Embedding 连接失败，已发送请求的计费结果可能未知。', 503, unknown=transmitted) from None
    finally:
        conn.close()
