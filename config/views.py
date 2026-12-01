"""独立服务探活及当前登录信息。"""
from django.http import JsonResponse
from rest_framework.decorators import api_view
from rest_framework.response import Response
from ai.identity import can_manage, tenant_for
from accounts.models import Tenant
from ops.permissions import can_switch_tenant, can_view_logs
from ops.events import update_context


def health(request):
    """存活探针不访问数据库，不冒充模型或队列就绪检查。"""
    return JsonResponse({'status': 'ok', 'service': 'neopm_ai'})


@api_view(['GET'])
def profile(request):
    """返回登录主体及所属租户，避免前端从客户端参数推断权限。"""
    tenant_id = tenant_for(request.user, request.headers.get('Tenant-Id'))
    tenant = Tenant.objects.get(pk=tenant_id)
    request._request.ops_tenant_id = tenant_id
    update_context(tenant_id=tenant_id, actor_id=request.user.pk)
    return Response({'id': request.user.pk, 'username': request.user.username,
                     'must_change_password': request.user.must_change_password,
                     'tenant_id': tenant_id, 'tenant_name': tenant.name if tenant else str(tenant_id),
                     'can_manage': can_manage(request.user),
                     'can_manage_channels': request.user.is_superuser or request.user.has_perm('accounts.manage_integrations'),
                     'can_manage_knowledge': request.user.is_superuser or request.user.has_perm('ai.manage_knowledge'), 'can_view_logs': can_view_logs(request.user),
                     'can_switch_tenant': can_switch_tenant(request.user)})
