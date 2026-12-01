"""Personal login, refresh and password rotation."""
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password, password_changed
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.exceptions import AuthenticationFailed, ValidationError
from rest_framework.response import Response
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer, TokenRefreshSerializer
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from .authentication import password_stamp


class LoginSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token['password_stamp'] = password_stamp(user)
        return token


class RefreshSerializer(TokenRefreshSerializer):
    def validate(self, attrs):
        token = self.token_class(attrs['refresh'])
        user = get_user_model().objects.filter(pk=token.get('user_id'), is_active=True).first()
        if user is None or (token.get('password_stamp') is not None
                            and token['password_stamp'] != password_stamp(user)):
            raise AuthenticationFailed('登录已失效，请重新登录。')
        return super().validate(attrs)


class LoginView(TokenObtainPairView):
    serializer_class = LoginSerializer


class RefreshView(TokenRefreshView):
    serializer_class = RefreshSerializer


class PasswordInput(serializers.Serializer):
    current_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    confirm_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)


@api_view(['POST'])
def change_password(request):
    form = PasswordInput(data=request.data)
    form.is_valid(raise_exception=True)
    values = form.validated_data
    with transaction.atomic():
        user = get_user_model().objects.select_for_update().get(pk=request.user.pk)
        if not user.check_password(values['current_password']):
            raise ValidationError({'current_password': ['当前密码错误。']})
        if values['new_password'] != values['confirm_password']:
            raise ValidationError({'confirm_password': ['两次密码不一致。']})
        if user.check_password(values['new_password']):
            raise ValidationError({'new_password': ['新密码不能与当前密码相同。']})
        try:
            validate_password(values['new_password'], user)
        except DjangoValidationError as error:
            raise ValidationError({'new_password': error.messages}) from None
        user.set_password(values['new_password'])
        user.must_change_password = False
        user.save(update_fields=['password', 'must_change_password'])
        password_changed(values['new_password'], user)
        refresh = LoginSerializer.get_token(user)
    return Response({'access': str(refresh.access_token), 'refresh': str(refresh),
                     'must_change_password': False})
