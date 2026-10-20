"""模型服务的精确域名授权；租户配置实时读取，保留旧部署名单兼容。"""
import ipaddress
import re
from urllib.parse import urlsplit

from django.db import transaction
from rest_framework.exceptions import PermissionDenied
from ops.events import emit
from .conf import option
from .errors import AIError
from .identity import can_manage, tenant_for

PRESETS = (
    {'id': 'deepseek', 'name': 'DeepSeek', 'hostname': 'api.deepseek.com',
     'base_url': 'https://api.deepseek.com/v1', 'protocols': ['chat_completions']},
    {'id': 'qianwen', 'name': '千问 AI 平台', 'hostname': 'maas.qianwenaiapi.com',
     'base_url': 'https://maas.qianwenaiapi.com/compatible-mode/v1', 'protocols': ['chat_completions', 'embeddings']},
    {'id': 'bailian', 'name': '阿里云百炼', 'hostname': 'dashscope.aliyuncs.com',
     'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1', 'protocols': ['chat_completions', 'embeddings']},
)


def deployment_hosts():
    value = option('ALLOWED_MODEL_HOSTS', '')
    values = value if isinstance(value, (list, tuple)) else value.split(',')
    return {host.strip().lower() for host in values if host.strip()}


def is_allowed(host, tenant_id=None):
    if tenant_id is not None:
        from .models import ModelServiceHost
        state = ModelServiceHost.objects.filter(tenant_id=tenant_id, hostname=host).values_list('is_enabled', flat=True).first()
        if state is not None:
            return state
    return host in deployment_hosts() or any(item['hostname'] == host for item in PRESETS)


def authorize(user, tenant_id):
    user.refresh_from_db()
    for key in ('_perm_cache', '_user_perm_cache', '_group_perm_cache'):
        user.__dict__.pop(key, None)
    tenant_for(user, str(tenant_id))
    if not (can_manage(user) or user.has_perm('ai.manage_knowledge')):
        raise PermissionDenied('需要模型配置或知识库管理权限。')


def normalize(value):
    value = value.strip()
    if '://' in value:
        try:
            parsed = urlsplit(value)
            if (parsed.scheme != 'https' or parsed.username or parsed.password or parsed.query or parsed.fragment
                    or (parsed.port or 443) != 443):
                raise ValueError()
            value = parsed.hostname or ''
        except ValueError:
            raise AIError('invalid_model_host', '请填写域名或不含凭证和查询参数的 HTTPS 443 基础地址。') from None
    try:
        host = value.encode('idna').decode('ascii').lower()
    except UnicodeError:
        raise AIError('invalid_model_host', '域名格式无效。') from None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        raise AIError('invalid_model_host', '请填写服务域名，不支持直接添加 IP 地址。')
    if (len(host) > 253 or '.' not in host or host.endswith('.') or host.endswith('.localhost') or
        any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in host.split('.'))):
        raise AIError('invalid_model_host', '请填写完整服务域名，不支持通配符、端口或路径。')
    return host


def listing(user, tenant_id):
    authorize(user, tenant_id)
    from .models import ModelServiceHost
    rows = {item['hostname']: {'hostname': item['hostname'], 'label': item['name'], 'source': 'preset', 'is_enabled': True} for item in PRESETS}
    for host in sorted(deployment_hosts()):
        rows.setdefault(host, {'hostname': host, 'label': host, 'source': 'deployment', 'is_enabled': True})
    for item in ModelServiceHost.objects.filter(tenant_id=tenant_id):
        rows[item.hostname] = {'hostname': item.hostname, 'label': item.label or item.hostname,
            'source': rows.get(item.hostname, {}).get('source', 'custom'), 'is_enabled': item.is_enabled}
    return {'hosts': sorted(rows.values(), key=lambda item: (item['source'], item['hostname'])),
        'presets': [{**item, 'is_enabled': rows[item['hostname']]['is_enabled']} for item in PRESETS]}


def save(user, tenant_id, values):
    authorize(user, tenant_id)
    from .models import ModelServiceHost
    host = normalize(values['hostname'])
    with transaction.atomic():
        item, created = ModelServiceHost.objects.update_or_create(tenant_id=tenant_id, hostname=host,
            defaults={'label': values.get('label', ''), 'is_enabled': values.get('is_enabled', True), 'owner_id': user.pk})
    emit('model_host.updated', message=('模型服务域名已启用：' if item.is_enabled else '模型服务域名已停用：') + host,
         tenant_id=tenant_id, actor_id=user.pk, status='enabled' if item.is_enabled else 'disabled')
    return item, created
