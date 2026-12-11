"""系统凭证认证与授权；外部用户仅由持有有效系统令牌的后端声明。"""
import secrets
import uuid
from datetime import timedelta
from django.apps import apps
from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.db import transaction
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework_simplejwt.tokens import Token
from ops.events import emit
from .rate_limits import consume, redis_connection

SCOPES = ('analysis', 'agent', 'knowledge', 'contracts:write', 'scenarios:execute')
DEFAULT_SCOPES = ['analysis', 'agent', 'knowledge']


class SystemAccessToken(Token):
    token_type = 'integration_access'
    lifetime = timedelta(minutes=15)


def rotate(client):
    """轮换版本同时撤销已签发系统令牌，明文仅返回这一次。"""
    secret = secrets.token_urlsafe(48)
    client.secret_hash = make_password(secret)
    client.credential_version += 1
    client.save(update_fields=['secret_hash', 'credential_version'])
    return secret


def alert_once(key, event, **fields):
    """异常事件最多每个作用域每分钟写一次，交由现有运维日志查看。"""
    import hashlib
    name = 'neopm:security:' + hashlib.sha256(key.encode()).hexdigest()
    try:
        if getattr(settings, 'API_RATE_LIMIT_BACKEND', 'redis') == 'memory':
            consume([(name, 1, 60)])
        elif not redis_connection(settings.API_RATE_LIMIT_REDIS_URL).set(name, '1', nx=True, ex=60):
            return
        emit(event, message='接口访问触发安全保护，请检查接入系统', level='WARNING', **fields)
    except Exception:
        # 告警失败不能覆盖原来的拒绝结果。
        pass


def identity_for(user, lock=False):
    if not apps.is_installed('accounts') or not getattr(user, 'is_integration_identity', False):
        return None
    model = apps.get_model('accounts', 'ExternalIdentity')
    identity = model.objects.select_related('client__tenant', 'client__identity_source', 'tenant_binding__source',
        'tenant_binding__tenant').filter(user_id=user.pk).first()
    if identity is None:
        raise PermissionDenied('外部用户映射不可用。')
    if lock:
        Client = apps.get_model('accounts', 'IntegrationClient')
        identity.client = Client.objects.select_for_update(of=('self',)).select_related('tenant', 'identity_source').get(pk=identity.client_id)
    client = identity.client
    if (not client.is_active or not client.tenant.is_active or not identity.is_active
            or not user.is_active or user.is_locked
            or user.is_superuser or user.is_staff):
        raise PermissionDenied('接入系统或外部用户不可用。')
    if client.identity_source_id:
        binding = identity.tenant_binding
        if (binding is None or binding.source_id != client.identity_source_id
                or binding.tenant_id != user.tenant_id
                or binding.source.owner_tenant_id != client.tenant_id):
            raise PermissionDenied('外部身份数据空间不匹配。')
        from .identity_sources import external_context
        external_context(binding, identity.external_id)
    elif identity.tenant_binding_id or client.tenant_id != user.tenant_id:
        raise PermissionDenied('接入系统或外部用户不可用。')
    return identity


def require_scope(user, scope):
    identity = identity_for(user)
    if identity and scope not in identity.client.scopes:
        raise PermissionDenied('接入系统未获授权使用此能力。')
    return identity


def authorize_route(request, client):
    """显式允许业务入口，新增接口默认拒绝系统令牌访问。"""
    match = request.resolver_match
    view = getattr(match.func, 'view_class', None) if match else None
    module, name = (view.__module__, view.__name__) if view else ('', '')
    method = request.method
    scope = None
    if module == 'ai.views':
        if name in ('TaskListView', 'TaskDetailView', 'TaskCancelView', 'TaskRetryView', 'UsageView'):
            scope = 'analysis'
        elif name in ('IndexView', 'ScenarioListView') and method in ('GET', 'HEAD', 'OPTIONS'):
            if client.scopes:
                return
    elif module == 'ai.agent_views' and name in (
            'OptionsView', 'ConversationsView', 'ConversationView', 'MessageView', 'DraftView', 'ConfirmView'):
        scope = 'contracts:write' if name == 'ConfirmView' else 'agent'
        if scope == 'contracts:write' and 'agent' not in client.scopes:
            raise PermissionDenied('接入系统未获助手授权。')
    elif module == 'ai.contracts.views':
        if name in ('FieldsView', 'DraftListView', 'DraftDetailView'):
            scope = 'analysis'
        elif name == 'DraftConfirmView':
            scope = 'contracts:write'
    elif module == 'ai.workflows.views':
        if name == 'ConfirmationView' or (name == 'ExecutionView' and method == 'POST'):
            scope = 'scenarios:execute'
            if 'analysis' not in client.scopes:
                raise PermissionDenied('业务执行还需要分析能力授权。')
        elif name == 'ExecutionView' and method in ('GET', 'HEAD', 'OPTIONS'):
            scope = 'analysis'
    elif module == 'ai.knowledge.views' and name in ('OptionsView', 'QueryView', 'SourceView', 'DownloadView'):
        scope = 'knowledge'
    if not scope or scope not in client.scopes:
        raise PermissionDenied('接入系统无权访问该接口。')


def throttle_client(request, client):
    read = request.method in ('GET', 'HEAD', 'OPTIONS')
    group, capacity = ('read', client.read_per_minute) if read else ('write', client.write_per_minute)
    try:
        consume([(f'client:{client.pk}:burst', client.burst_per_second, 1),
                 (f'client:{client.pk}:{group}', capacity, 60)])
    except Exception:
        alert_once('client:' + str(client.pk), 'security.client_rate.failed', client_id=str(client.pk), tenant_id=client.tenant_id)
        raise


def authenticate_system(request, token):
    from .models import IntegrationClient, ExternalIdentity, User, IdentityTenantBinding
    try:
        if token.get('aud') != 'neopm-ai-integration':
            raise AuthenticationFailed('系统访问令牌受众无效。')
        key = uuid.UUID(str(token['client_id']))
        client = IntegrationClient.objects.select_related('tenant', 'identity_source').get(pk=key)
    except (ValueError, KeyError, IntegrationClient.DoesNotExist):
        raise AuthenticationFailed('系统访问令牌无效。') from None
    if not client.is_active or not client.tenant.is_active or token.get('credential_version') != client.credential_version:
        raise AuthenticationFailed('系统凭证已停用或更新，请重新获取令牌。')
    # 先做系统限流，再查询/创建用户映射，不能靠不停换外部用户绕过限制。
    throttle_client(request, client)
    authorize_route(request, client)
    external_id = request.headers.get('X-External-User-Id', '')
    if not external_id or len(external_id) > 128 or external_id.strip() != external_id or any(ord(c) < 32 for c in external_id):
        raise PermissionDenied('需要有效的 X-External-User-Id。')
    binding = None
    target_tenant_id = client.tenant_id
    if client.identity_source_id:
        external_tenant = request.headers.get('X-External-Tenant-Id', '')
        bindings = IdentityTenantBinding.objects.select_related('source', 'tenant').filter(
            source_id=client.identity_source_id, is_active=True)
        # 当前系统绑定是默认身份范围；旧版绑定仍须显式提供范围。
        if client.identity_source.owner_tenant_id != client.tenant_id:
            raise PermissionDenied('需要有效的外部业务租户。')
        if client.identity_source.multi_tenant:
            from .identity_tenants import resolve_binding
            binding = resolve_binding(client.identity_source, external_tenant, external_id)
        else:
            binding = (bindings.filter(external_tenant_id=external_tenant).first() if external_tenant
                       else bindings.filter(tenant_id=client.tenant_id).first())
        if binding is None:
            raise PermissionDenied('需要有效的外部业务租户。')
        target_tenant_id = binding.tenant_id
    if request.headers.get('Tenant-Id') not in (None, str(target_tenant_id)):
        raise PermissionDenied('接入系统不能切换租户。')
    if binding:
        from .identity_sources import external_context
        external_context(binding, external_id)
    with transaction.atomic():
        # 与停用/轮换及同一外部身份首次创建串行，防止并发创建孤立用户。
        client = IntegrationClient.objects.select_for_update(of=('self',)).select_related('tenant', 'identity_source').get(pk=client.pk)
        if not client.is_active or not client.tenant.is_active or token['credential_version'] != client.credential_version:
            raise AuthenticationFailed('系统凭证已停用或更新。')
        authorize_route(request, client)
        identity = ExternalIdentity.objects.select_related('user').filter(client=client, tenant_binding=binding, external_id=external_id).first()
        if identity is None:
            user = User.objects.create(username='integration_' + uuid.uuid4().hex, tenant_id=target_tenant_id,
                                       password=make_password(None), is_integration_identity=True)
            identity = ExternalIdentity.objects.create(client=client, tenant_binding=binding, external_id=external_id, user=user)
    user = identity.user
    identity_for(user)
    request.integration_client = client
    return user, token
