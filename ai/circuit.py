"""租户/配置隔离的最小熔断；只有有效探测持有者能够恢复 CLOSED。"""
import time
import uuid
from django.conf import settings
from accounts.rate_limits import redis_connection
from ops.events import emit
from .conf import option, integer


SCRIPT = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2])/1000000
local op = ARGV[1]
local state = redis.call('HGET', KEYS[1], 'state') or 'CLOSED'
local version = tonumber(redis.call('HGET', KEYS[1], 'version') or '0')
local cooldown = tonumber(ARGV[2])
local member = ARGV[3]
local function open()
  version = version + 1
  redis.call('HSET', KEYS[1], 'state', 'OPEN', 'version', version, 'due', now+cooldown)
  redis.call('ZADD', KEYS[4], now+cooldown, member)
end
if op == 'read' then return {state, tostring(version)} end
if op == 'claim' then
  local due = tonumber(redis.call('HGET', KEYS[1], 'due') or '0')
  if state == 'CLOSED' or due > now or redis.call('EXISTS', KEYS[3]) == 1 then return {} end
  version = version+1
  redis.call('SET', KEYS[3], ARGV[4], 'EX', ARGV[5])
  redis.call('HSET', KEYS[1], 'state', 'HALF_OPEN', 'version', version)
  redis.call('ZADD', KEYS[4], now+tonumber(ARGV[5]), member)
  return {ARGV[4], tostring(version)}
end
if op == 'finish' then
  if state ~= 'HALF_OPEN' or version ~= tonumber(ARGV[5]) or redis.call('GET', KEYS[3]) ~= ARGV[4] then return 0 end
  redis.call('DEL', KEYS[3])
  if ARGV[6] == '1' then
    redis.call('HSET', KEYS[1], 'state', 'CLOSED', 'version', version+1, 'consecutive', 0)
    redis.call('DEL', KEYS[2])
    redis.call('ZREM', KEYS[4], member)
  else open() end
  return 1
end
if op == 'record' then
  if state ~= 'CLOSED' or version ~= tonumber(ARGV[4]) then return 0 end
  -- 去重 TTL 大于调用生命周期；旧版本结果永远不能恢复新熔断。
  if not redis.call('SET', KEYS[5], '1', 'NX', 'EX', 86400) then return 0 end
  local window = tonumber(ARGV[7])
  redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now-window)
  local rows = redis.call('ZRANGE', KEYS[2], 0, -1)
  local consecutive = 0
  local failures = 0
  for _, row in ipairs(rows) do
    if string.sub(row, -1) == '1' then failures=failures+1; consecutive=consecutive+1 else consecutive=0 end
  end
  local failed = tonumber(ARGV[6])
  failures = failures+failed
  if failed == 1 then consecutive=consecutive+1 else consecutive=0 end
  redis.call('ZADD', KEYS[2], now, ARGV[5]..'|'..failed)
  redis.call('EXPIRE', KEYS[2], math.ceil(window*2))
  redis.call('HSET', KEYS[1], 'consecutive', consecutive)
  local total = #rows+1
  if consecutive >= tonumber(ARGV[8]) or (total >= tonumber(ARGV[9]) and failures*100/total >= tonumber(ARGV[10])) then
    open()
    return {1, consecutive, total, failures}
  end
end
return 0
"""

_last_warning = 0


def enabled():
    return str(option('CIRCUIT_ENABLED', 'true')).lower() in ('1', 'true', 'yes')


def client():
    return redis_connection(option('CIRCUIT_REDIS_URL', getattr(settings, 'API_RATE_LIMIT_REDIS_URL', 'redis://127.0.0.1:6379/0')))


def prefix():
    return option('CIRCUIT_KEY_PREFIX', 'neopm:ai:circuit:')


def execute(op, tenant_id, configuration_id, *args):
    global _last_warning
    if not enabled():
        return None
    base = f'{prefix()}{tenant_id}:{configuration_id}'
    attempt = args[1] if op == 'record' else ''
    try:
        return client().eval(SCRIPT, 5, base+':state', base+':window', base+':probe',
            prefix()+'due', base+':seen:'+str(attempt), op, integer('CIRCUIT_COOLDOWN', 60),
            f'{tenant_id}:{configuration_id}', *args)
    except Exception:
        # 仅新增熔断 fail-open，既有限流检查不受此分支影响。
        if time.monotonic()-_last_warning > 60:
            _last_warning = time.monotonic()
            emit('model_circuit_redis_unavailable', level='WARNING')
        return None


def state(tenant_id, configuration_id):
    result = execute('read', tenant_id, configuration_id)
    return (result[0].decode(), int(result[1])) if result else ('CLOSED', 0)


def blocked(tenant_id, configuration_id):
    return state(tenant_id, configuration_id)[0] != 'CLOSED'


def record(tenant_id, configuration_id, attempt_id, version, error=None):
    if error is not None and error.code == 'provider_error' and not error.unknown:
        return
    if error is not None and (error.request_sent is False or error.code not in {
            'rate_limited', 'provider_quota', 'invalid_api_key', 'provider_permission',
            'model_unavailable', 'provider_timeout', 'network_unavailable', 'provider_error'}):
        return
    result = execute('record', tenant_id, configuration_id, version, str(attempt_id), int(error is not None),
                     integer('CIRCUIT_WINDOW', 60), integer('CIRCUIT_FAILURES', 3),
                     integer('CIRCUIT_MIN_SAMPLES', 10), integer('CIRCUIT_FAILURE_PERCENT', 50))
    if isinstance(result, list) and result[0] == 1:
        emit('model_circuit_opened', level='WARNING', tenant_id=tenant_id, configuration_id=configuration_id,
             consecutive_failures=result[1], sample_count=result[2], failure_percent=100*result[3]/result[2])


def claim(tenant_id, configuration_id):
    result = execute('claim', tenant_id, configuration_id, uuid.uuid4().hex, 90)
    if result:
        emit('model_circuit_half_open', tenant_id=tenant_id, configuration_id=configuration_id)
        return result[0].decode(), int(result[1])


def finish(tenant_id, configuration_id, lease, success):
    if lease and execute('finish', tenant_id, configuration_id, *lease, int(success)) == 1:
        emit('model_circuit_recovered' if success else 'model_health_check_failed',
             tenant_id=tenant_id, configuration_id=configuration_id)


def schedule_checks():
    if not enabled():
        return
    from .tasks import check_model_health
    try:
        clock = client().time()
        due = client().zrangebyscore(prefix()+'due', '-inf', clock[0]+clock[1]/1000000, start=0, num=100)
        for member in due:
            tenant_id, configuration_id = map(int, member.decode().split(':'))
            lease = claim(tenant_id, configuration_id)
            if lease:
                try:
                    check_model_health.apply_async(args=[tenant_id, configuration_id, lease], expires=40, retry=False)
                except Exception:
                    finish(tenant_id, configuration_id, lease, False)
    except Exception:
        emit('model_health_check_schedule_failed', level='WARNING')
