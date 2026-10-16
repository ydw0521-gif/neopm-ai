"""日志读取与跨租户上下文分别授权，普通用户不能靠请求头切换租户。"""


def can_view_logs(user):
    return bool(user and user.is_authenticated and (user.is_superuser or user.has_perm('ops.view_runtimelog')))


def can_switch_tenant(user):
    return bool(user and user.is_authenticated and (user.is_superuser or user.has_perm('ops.cross_tenant_access')))
