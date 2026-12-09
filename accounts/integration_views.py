"""系统令牌及管理员凭证管理接口；不记录认证请求或响应正文。"""
import base64
import binascii
from urllib.parse import unquote
from datetime import timedelta
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from rest_framework.authentication import get_authorization_header
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied, ValidationError
from rest_framework.parsers import FormParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from accounts.authentication import JWTAuthentication
from ai.identity import tenant_for
from ops.events import emit
from .models import ChatChannel, IntegrationClient
from .rate_limits import consume
from .system_auth import DEFAULT_SCOPES, SCOPES, SystemAccessToken, alert_once, rotate

DUMMY_HASH = make_password('invalid-integration-credential')


class TokenView(APIView):
    def get_exception_handler(self):
        # 认证协议端点保留既有 error/detail 格式，不套业务错误信封。
        from rest_framework.views import exception_handler
        return exception_handler

    authentication_classes = ()
    permission_classes = (AllowAny,)
    parser_classes = (FormParser,)

    def post(self, request):
        if request.data.get('grant_type') != 'client_credentials':
            return Response({'error': 'unsupported_grant_type'}, status=400)
        if set(request.data) != {'grant_type'}:
            return Response({'error': 'invalid_request', 'error_description': '仅接受服务端登记的授权范围。'}, status=400)
        try:
            parts = get_authorization_header(request).split()
            if len(parts) != 2 or parts[0].lower() != b'basic' or len(parts[1]) > 1024:
                raise ValueError()
            decoded = base64.b64decode(parts[1], validate=True).decode('utf-8')
            key, secret = (unquote(value) for value in decoded.split(':', 1))
            client = IntegrationClient.objects.select_related('tenant').filter(pk=key).first()
        except (ValueError, UnicodeError, binascii.Error, DjangoValidationError):
            # UUID 解析和错误头格式均返回统一认证错误，不回显提交值。
            client, secret = None, ''
        valid = check_password(secret, client.secret_hash if client else DUMMY_HASH)
        if (not valid or not client or not client.is_active or not client.tenant.is_active
                or (client.identity_source_id and (not client.identity_source.is_active
                    or client.identity_source.owner_tenant_id != client.tenant_id))):
            alert_once('token:' + request.META.get('REMOTE_ADDR', '') + ':' + (str(client.pk) if client else 'unknown'),
                       'security.client_auth.failed', client_id=str(client.pk) if client else None,
                       tenant_id=client.tenant_id if client else None)
            result = Response({'error': 'invalid_client'}, status=401)
            result['WWW-Authenticate'] = 'Basic realm="integration"'
        else:
            # 同一系统重新换令牌也共用频率桶，不按 access token 计数。
            consume([(f'token:client:{client.pk}', 10, 60)])
            token = SystemAccessToken()
            token.set_exp(lifetime=timedelta(seconds=settings.INTEGRATION_TOKEN_SECONDS))
            token['client_id'] = str(client.pk)
            token['credential_version'] = client.credential_version
            token['aud'] = 'neopm-ai-integration'
            result = Response({'access_token': str(token), 'token_type': 'Bearer',
                               'expires_in': settings.INTEGRATION_TOKEN_SECONDS, 'scope': ' '.join(client.scopes)})
        result['Cache-Control'] = 'no-store'
        result['Pragma'] = 'no-cache'
        return result


class ClientInput(serializers.ModelSerializer):
    scopes = serializers.ListField(child=serializers.ChoiceField(choices=SCOPES), allow_empty=False, required=False)

    class Meta:
        model = IntegrationClient
        fields = ('id', 'name', 'identity_source', 'scopes', 'is_active', 'read_per_minute', 'write_per_minute',
                  'burst_per_second', 'max_concurrency', 'max_pending', 'created_at')
        read_only_fields = ('id', 'created_at')

    def validate(self, attrs):
        source = attrs.get('identity_source', self.instance.identity_source if self.instance else None)
        if source and source.is_deleted and attrs.get('is_active', self.instance.is_active if self.instance else True):
            raise ValidationError('此凭证的身份来源已删除，请配置新的身份来源并新建凭证。')
        return attrs

    def validate_identity_source(self, value):
        tenant_id = self.context['tenant_id']
        if value and ((value.owner_tenant_id != tenant_id and not self.context.get('platform_admin')) or not value.is_active or value.is_deleted):
            raise ValidationError('身份源不属于当前客户或已停用。')
        if self.instance and value != self.instance.identity_source:
            raise ValidationError('接入凭证的身份来源不可更换，请创建新凭证。')
        return value

    def to_internal_value(self, data):
        if set(data) - set(self.fields) or set(data) & {'id', 'created_at'}:
            raise ValidationError({'non_field_errors': ['请求包含不可设置的字段。']})
        return super().to_internal_value(data)


class ManageClientsView(APIView):
    authentication_classes = (JWTAuthentication,)
    permission_classes = (IsAuthenticated,)

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if getattr(request.user, 'is_integration_identity', False) or not (
                request.user.is_superuser or request.user.has_perm('accounts.manage_integrations')):
            raise PermissionDenied('需要接入系统管理权限。')
        self.tenant_id = tenant_for(request.user, request.headers.get('Tenant-Id'))

    def get(self, request):
        rows = IntegrationClient.objects.all() if request.user.is_superuser else IntegrationClient.objects.filter(tenant_id=self.tenant_id)
        return Response(ClientInput(rows, many=True).data)

    def post(self, request):
        serializer = ClientInput(data=request.data, context={'tenant_id': self.tenant_id, 'platform_admin': request.user.is_superuser})
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            source = serializer.validated_data.get('identity_source')
            client = serializer.save(tenant_id=source.owner_tenant_id if source else self.tenant_id,
                scopes=serializer.validated_data.get('scopes', DEFAULT_SCOPES.copy()))
            secret = rotate(client)
        emit('integration.created', message='已登记接入系统', tenant_id=client.tenant_id, client_id=str(client.pk))
        response = Response({**ClientInput(client).data, 'client_secret': secret}, status=201)
        response['Cache-Control'] = 'no-store'
        return response


class ClientView(ManageClientsView):
    def get(self, request, client_id):
        client = self.get_client(client_id)
        return Response(ClientInput(client).data)

    def get_client(self, client_id, lock=False):
        rows = IntegrationClient.objects.filter(pk=client_id)
        if not self.request.user.is_superuser:
            rows = rows.filter(tenant_id=self.tenant_id)
        client = (rows.select_for_update() if lock else rows).first()
        if client is None:
            from rest_framework.exceptions import NotFound
            raise NotFound('接入系统不存在。')
        return client

    def check_unmanaged(self, client):
        if ChatChannel.objects.filter(client=client).exists():
            raise ValidationError('请在渠道接入中管理该机器人的接入配置。')

    def patch(self, request, client_id):
        with transaction.atomic():
            client = self.get_client(client_id, True)
            self.check_unmanaged(client)
            serializer = ClientInput(client, data=request.data, partial=True,
                context={'tenant_id': self.tenant_id, 'platform_admin': request.user.is_superuser})
            serializer.is_valid(raise_exception=True)
            # 停用时推进版本：日后重新启用也不恢复旧令牌。
            if serializer.validated_data.get('is_active') is False and client.is_active:
                client.credential_version += 1
            serializer.save()
        emit('integration.updated', message='已更新接入系统权限或限制', tenant_id=client.tenant_id, client_id=str(client.pk))
        return Response(ClientInput(client).data)

    def post(self, request, client_id):
        from rest_framework.exceptions import MethodNotAllowed
        raise MethodNotAllowed('POST')


class RotateView(ClientView):
    http_method_names = ['post', 'options']

    def post(self, request, client_id):
        if request.data:
            raise ValidationError('轮换密钥不接受额外参数。')
        with transaction.atomic():
            client = self.get_client(client_id, True)
            self.check_unmanaged(client)
            secret = rotate(client)
        emit('integration.rotated', message='已轮换接入系统密钥并撤销旧令牌', tenant_id=client.tenant_id, client_id=str(client.pk))
        response = Response({'client_id': str(client.pk), 'client_secret': secret})
        response['Cache-Control'] = 'no-store'
        return response
