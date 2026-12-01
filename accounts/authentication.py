"""Enforce password rotation on every personal JWT request."""
import hashlib
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework_simplejwt.authentication import JWTAuthentication as BaseJWTAuthentication


def password_stamp(user):
    return hashlib.sha256(user.password.encode()).hexdigest()


class JWTAuthentication(BaseJWTAuthentication):
    def authenticate(self, request):
        result = super().authenticate(request)
        if result is None:
            return None
        user, token = result
        stamp = token.get('password_stamp')
        if stamp is not None and stamp != password_stamp(user):
            raise AuthenticationFailed('密码已修改，请重新登录。')
        if getattr(user, 'must_change_password', False) and request.path not in (
                '/api/auth/me/', '/api/auth/password/'):
            raise PermissionDenied('首次登录必须修改密码。', code='password_change_required')
        return result
