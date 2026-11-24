"""管理企业微信聊天渠道。凭证只接收，不从管理接口返回。"""
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response

from ai.errors import AIError
from ai.security import encrypt
from ai.strict_serializers import StrictSerializer
from .integration_views import ManageClientsView
from .models import ChatChannel, IntegrationClient
from .system_auth import rotate


class ChannelInput(StrictSerializer):
    max_concurrency = serializers.IntegerField(min_value=1, max_value=64, default=8)
    max_pending = serializers.IntegerField(min_value=1, max_value=1000, default=100)
    name = serializers.CharField(max_length=100)
    bot_id = serializers.RegexField(r'^[A-Za-z0-9_-]+\Z', max_length=128)
    bot_secret = serializers.CharField(max_length=512, write_only=True)
    access_mode = serializers.ChoiceField(choices=('platform', 'allowlist'), default='platform')
    allowed_users = serializers.ListField(
        child=serializers.RegexField(r'^[^\s\x00-\x1f\x7f]+\Z', max_length=128),
        max_length=500, required=False)
    is_active = serializers.BooleanField(default=False)

    def validate(self, attrs):
        current = self.context.get('channel')
        mode = attrs.get('access_mode', current.access_mode if current else 'platform')
        users = attrs.get('allowed_users', current.allowed_users if current else [])
        if mode == 'allowlist' and not users:
            raise serializers.ValidationError({'allowed_users': '白名单模式至少填写一个成员 ID。'})
        if 'allowed_users' in attrs or mode == 'platform':
            attrs['allowed_users'] = list(dict.fromkeys(users)) if mode == 'allowlist' else []
        return attrs


def channel_data(channel):
    if not channel.client.is_active:
        state = 'disabled'
    elif channel.reported_at is None:
        state = 'pending'
    elif channel.reported_at < timezone.now() - timedelta(seconds=25):
        state = 'offline'
    else:
        state = channel.connection_state
    return {
        'id': channel.pk, 'name': channel.client.name, 'platform': 'wecom',
        'bot_id': channel.bot_id, 'has_secret': bool(channel.bot_secret),
        'access_mode': channel.access_mode, 'allowed_users': channel.allowed_users,
        'is_active': channel.client.is_active, 'status': state,
        'max_concurrency': channel.client.max_concurrency, 'max_pending': channel.client.max_pending,
    }


class ChatChannelsView(ManageClientsView):
    def queryset(self):
        return ChatChannel.objects.filter(client__tenant_id=self.tenant_id).select_related('client')

    def get(self, request):
        return Response({'data': [channel_data(item) for item in self.queryset().order_by('id')]})

    def post(self, request):
        serializer = ChannelInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = dict(serializer.validated_data)
        try:
            with transaction.atomic():
                client = IntegrationClient.objects.create(
                    tenant_id=self.tenant_id, name=values.pop('name'),
                    is_active=values.pop('is_active'), scopes=['agent', 'knowledge'],
                    max_concurrency=values.pop('max_concurrency'), max_pending=values.pop('max_pending'),
                    write_per_minute=600, read_per_minute=1200, burst_per_second=50)
                channel = ChatChannel.objects.create(client=client, client_secret=encrypt(rotate(client)),
                    bot_secret=encrypt(values.pop('bot_secret')), **values)
        except AIError as error:
            return Response({'code': error.code, 'message': error.message}, status=error.status)
        except IntegrityError:
            raise ValidationError({'bot_id': '该机器人已配置。'}) from None
        return Response({'data': channel_data(channel)}, status=201)


class ChatChannelView(ChatChannelsView):
    def get(self, request, channel_id):
        channel = self.queryset().filter(pk=channel_id).first()
        if channel is None:
            raise NotFound()
        return Response({'data': channel_data(channel)})

    def post(self, request, channel_id):
        from rest_framework.exceptions import MethodNotAllowed
        raise MethodNotAllowed('POST')

    def patch(self, request, channel_id):
        try:
            with transaction.atomic():
                channel = self.queryset().select_for_update().filter(pk=channel_id).first()
                if channel is None:
                    raise NotFound()
                serializer = ChannelInput(data=request.data, partial=True, context={'channel': channel})
                serializer.is_valid(raise_exception=True)
                values = dict(serializer.validated_data)
                client = channel.client
                name = values.pop('name', client.name)
                active = values.pop('is_active', client.is_active)
                secret = values.pop('bot_secret', None)
                concurrency = values.pop('max_concurrency', client.max_concurrency)
                pending = values.pop('max_pending', client.max_pending)
                restart = (concurrency != client.max_concurrency or pending != client.max_pending or active != client.is_active or secret is not None or
                           any(getattr(channel, name) != value for name, value in values.items()))
                if restart:
                    # 配置切换时撤销旧连接持有的系统令牌。
                    client.credential_version += 1
                    channel.revision += 1
                    channel.reported_at = None
                    channel.connection_state = 'connecting'
                client.max_concurrency = concurrency
                client.max_pending = pending
                client.name = name
                client.is_active = active
                client.save(update_fields=('name', 'is_active', 'credential_version', 'max_concurrency', 'max_pending'))
                if secret is not None:
                    channel.bot_secret = encrypt(secret)
                for key, value in values.items():
                    setattr(channel, key, value)
                channel.save()
        except AIError as error:
            return Response({'code': error.code, 'message': error.message}, status=error.status)
        except IntegrityError:
            raise ValidationError({'bot_id': '该机器人已配置。'}) from None
        return Response({'data': channel_data(channel)})
