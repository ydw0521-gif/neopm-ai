"""兼容管理员 JWT 与独立系统令牌，复用原有 owner_id 数据隔离。"""
from contextlib import contextmanager
from django.apps import apps
from django.db import transaction
from rest_framework.exceptions import AuthenticationFailed, Throttled
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import TokenError


class GatewayAuthentication(JWTAuthentication):
    def authenticate(self, request):
        header = self.get_header(request)
        raw = self.get_raw_token(header) if header is not None else None
        if raw is None:
            return None
        if apps.is_installed('accounts'):
            from accounts.system_auth import SystemAccessToken, authenticate_system
            try:
                token = SystemAccessToken(raw)
            except TokenError:
                pass
            else:
                return authenticate_system(request, token)
        result = super().authenticate(request)
        if result and getattr(result[0], 'is_integration_identity', False):
            raise AuthenticationFailed('外部身份只能使用系统访问令牌。')
        return result


def check_identity(user, scope=None):
    if not apps.is_installed('accounts'):
        return None
    from accounts.system_auth import identity_for, require_scope
    return require_scope(user, scope) if scope else identity_for(user)


def throttle_user(request):
    if not apps.is_installed('accounts') or getattr(request, 'integration_client', None):
        return
    from accounts.rate_limits import consume
    from django.conf import settings
    read = request.method in ('GET', 'HEAD', 'OPTIONS')
    cap = settings.API_USER_READ_PER_MINUTE if read else settings.API_USER_WRITE_PER_MINUTE
    consume([(f'user:{request.user.pk}:burst', settings.API_USER_BURST_PER_SECOND, 1),
             (f'user:{request.user.pk}:{"read" if read else "write"}', cap, 60)])


@contextmanager
def client_lock(user, scope='analysis'):
    """在同一事务中锁定系统，串行预留排队/模型并发容量。"""
    with transaction.atomic():
        identity = check_identity(user, scope)
        if identity:
            from accounts.system_auth import identity_for
            identity = identity_for(user, lock=True)
            if scope not in identity.client.scopes:
                from rest_framework.exceptions import PermissionDenied
                raise PermissionDenied('接入系统授权已更新。')
        yield identity


def owner_ids(identity):
    from accounts.models import ExternalIdentity
    return ExternalIdentity.objects.filter(client_id=identity.client_id).values('user_id')


def check_queue(identity):
    if identity:
        from .models import AnalysisTask
        if AnalysisTask.objects.filter(owner_id__in=owner_ids(identity), status=AnalysisTask.PENDING).count() >= identity.client.max_pending:
            raise Throttled(wait=5, detail='接入系统等待任务数已达上限，请稍后重试。')


def check_model_slots(identity):
    if identity:
        from .models import CallAttempt
        if CallAttempt.objects.filter(owner_id__in=owner_ids(identity), status='running').count() >= identity.client.max_concurrency:
            from .errors import AIError
            raise AIError('concurrency_limit', '接入系统模型并发已达上限，请稍后重试。', 429)


def task_slots_available(identity):
    if not identity:
        return True
    from .models import AnalysisTask
    return AnalysisTask.objects.filter(owner_id__in=owner_ids(identity),
        status__in=(AnalysisTask.RUNNING, AnalysisTask.CANCELLING)).count() < identity.client.max_concurrency
