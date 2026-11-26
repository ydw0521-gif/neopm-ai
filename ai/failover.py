"""文本模型容灾的公共决策；与供应商原有 retryable 语义分离。"""
from .conf import integer
from .errors import AIError


def initial_state(source, fallback_id=None):
    """v1：原始主模型由 task.configuration 提供，counts 仅在调用预留事务内增加。"""
    return {'version': 1, 'source': source, 'fallback_id': fallback_id,
            'actual_id': None, 'counts': {}, 'switched': False, 'reason': '', 'not_before': None}


def fallback_configuration(tenant_id, primary, fallback_id, prompt, tools=None, *, check_circuit=True):
    """只校验当前请求需要的能力；上下文采用服务明确声明的字符容量，不猜测 Token。"""
    from .models import ModelConfiguration
    from .security import decrypt
    import json
    candidate = ModelConfiguration.objects.filter(tenant_id=tenant_id, pk=fallback_id,
        is_enabled=True, protocol='chat_completions').exclude(encrypted_api_key='').first()
    if not candidate or candidate.pk == primary.pk:
        raise AIError('fallback_unavailable', '备用模型不可用。', 503)
    from .circuit import blocked
    if check_circuit and blocked(tenant_id, candidate.pk):
        raise AIError('fallback_circuit_open', '备用模型服务暂不可用。', 503)
    decrypt(candidate.encrypted_api_key)
    caps = candidate.capabilities
    size = len(json.dumps({'messages': prompt, 'tools': tools}, ensure_ascii=False))
    # context_chars 是管理员确认的服务输入字符保证，未知时不得用粗略分词推断兼容。
    if type(caps.get('context_chars')) is not int or caps['context_chars'] < size:
        raise AIError('fallback_incompatible', '备用模型上下文能力无法确认。', 503)
    required = []
    if tools is not None:
        if tools:
            required.append('tools')
        if any(item.get('tool_calls') or item.get('role') == 'tool' for item in prompt):
            required.append('tool_history')
    elif primary.json_mode:
        required.append('json_object')
    if primary.thinking_mode != 'default':
        required.append('thinking_' + primary.thinking_mode)
    if candidate.max_output_tokens < primary.max_output_tokens or any(caps.get(key) is not True for key in required):
        raise AIError('fallback_incompatible', '备用模型不满足当前请求能力或输出上限。', 503)
    return candidate


SAFE_FALLBACK_CODES = frozenset({
    'rate_limited', 'provider_quota', 'invalid_api_key',
    'provider_permission', 'model_unavailable',
})


def can_fallback(error):
    # unknown 优先于错误白名单，防止已处理请求被跨模型重复计费。
    if error.unknown:
        return False
    return error.code in SAFE_FALLBACK_CODES or (
        error.code in ('network_unavailable', 'provider_timeout') and error.request_sent is False)


def retry_delay(error, retry, *, remaining, agent=False):
    """返回可等待的秒数；None 表示不能重试，绝不截短供应商等待时间。"""
    if error.unknown or not error.retryable:
        return None
    delay = max(min(2 ** retry, 5), error.retry_after or 0)
    limit = integer('AGENT_MAX_RETRY_WAIT', 5) if agent else integer('MAX_RETRY_WAIT', 30)
    return delay if delay <= limit and delay < remaining else None
