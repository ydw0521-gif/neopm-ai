from django.apps import apps
from django.conf import settings
from ops.permissions import can_switch_tenant
from rest_framework.exceptions import PermissionDenied


def tenant_for(user, header=None):
    """从真实登录用户确定有效租户，禁止普通用户通过请求头切换租户。"""
    if not user or not user.is_authenticated or not user.is_active:
        raise PermissionDenied('用户不可用。')
    if getattr(user, 'is_delete', False) or getattr(user, 'is_locked', False):
        raise PermissionDenied('用户不可用。')
    from .system_access import check_identity
    check_identity(user)
    tenant_field = user._meta.get_field(settings.AI_USER_TENANT_FIELD)
    tenant_id = getattr(user, tenant_field.attname, None)
    if tenant_id is None and user.is_superuser:
        try:
            tenant_id = int(header)
        except (ValueError, TypeError):
            raise PermissionDenied('系统管理员需要指定 Tenant-Id。') from None
    if header is not None and str(header) != str(tenant_id):
        if not can_switch_tenant(user):
            raise PermissionDenied('租户不匹配。')
        try:
            tenant_id = int(header)
        except (ValueError, TypeError):
            raise PermissionDenied('租户标识无效。') from None
    if tenant_id is None:
        raise PermissionDenied('租户不匹配。')
    Tenant = apps.get_model(settings.AI_TENANT_MODEL)
    if not Tenant.objects.filter(pk=tenant_id, is_active=True).exists():
        raise PermissionDenied('租户不可用。')
    return tenant_id


def can_manage(user):
    """判断是否拥有 AI 配置管理权限，不额外授予业务资料权限。"""
    return not getattr(user, 'is_integration_identity', False) and (user.is_superuser or user.has_perm('ai.manage_ai'))
