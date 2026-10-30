"""跨进程原子限流；生产使用 Redis，测试显式切换内存实现。"""
import hashlib
import math
import threading
import time
from functools import lru_cache

from django.conf import settings
from rest_framework.exceptions import APIException, Throttled

# 一次 Lua 同时检查多个窗口，拒绝时不消耗其他窗口的额度。
SCRIPT = """
local clock = redis.call('TIME')
local now = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
local rows = {}
local wait = 0
for i, key in ipairs(KEYS) do
  local cap = tonumber(ARGV[(i-1)*2+1])
  local window = tonumber(ARGV[(i-1)*2+2])
  local row = redis.call('HMGET', key, 'tokens', 'at')
  local at = tonumber(row[2]) or now
  local tokens = math.min(cap, (tonumber(row[1]) or cap) + math.max(0, now-at)*cap/window)
  rows[i] = {tokens, window, cap}
  if tokens < 1 then wait = math.max(wait, math.ceil((1-tokens)*window/cap)) end
end
if wait > 0 then return wait end
for i, key in ipairs(KEYS) do
  redis.call('HSET', key, 'tokens', rows[i][1]-1, 'at', now)
  redis.call('PEXPIRE', key, rows[i][2]*2)
end
return 0
"""


class LimiterUnavailable(APIException):
    status_code = 503
    default_detail = '接口保护服务暂不可用，请稍后重试。'
    default_code = 'limiter_unavailable'


@lru_cache(maxsize=4)
def redis_connection(url):
    import redis
    return redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)


_memory = {}
_lock = threading.Lock()


def reset_memory():
    """仅供隔离测试清理；生产不依赖进程内计数。"""
    with _lock:
        _memory.clear()


def consume(policies):
    """策略为 (作用域, 桶容量, 补满时间秒数)；不按令牌或用户重置系统总额度。"""
    keys = ['neopm:rate:' + hashlib.sha256(str(key).encode()).hexdigest() for key, _, _ in policies]
    if getattr(settings, 'API_RATE_LIMIT_BACKEND', 'redis') == 'memory':
        if not getattr(settings, 'API_RATE_LIMIT_TESTING', False):
            raise LimiterUnavailable()
        with _lock:
            now = time.monotonic()
            # 测试后端也回收旧窗口，避免测试进程长期保留已失效键。
            for key in list(_memory):
                if _memory[key][2] <= now:
                    del _memory[key]
            rows = []
            wait = 0
            for key, (_, cap, window) in zip(keys, policies):
                tokens, at, _ = _memory.get(key, (float(cap), now, now+window*2))
                tokens = min(cap, tokens + max(0, now-at)*cap/window)
                rows.append((key, tokens, window))
                if tokens < 1:
                    wait = max(wait, math.ceil((1-tokens)*window/cap))
            if not wait:
                for key, tokens, window in rows:
                    _memory[key] = (tokens-1, now, now+window*2)
    else:
        args = [value for _, cap, window in policies for value in (cap, window*1000)]
        try:
            wait = redis_connection(settings.API_RATE_LIMIT_REDIS_URL).eval(SCRIPT, len(keys), *keys, *args) / 1000
        except Exception:
            # Redis 故障时不静默放行，避免攻击正好绕过保护。
            raise LimiterUnavailable() from None
    if wait:
        raise Throttled(wait=max(1, math.ceil(wait)), detail='请求过于频繁，请稍后重试。')
