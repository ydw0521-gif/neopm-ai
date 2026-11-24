"""持久投递状态。调用方必须持有渠道会话锁，禁止同一渠道多执行器。"""
import json
import uuid
from datetime import timedelta

from asgiref.sync import sync_to_async
from django.db import close_old_connections
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from ai.security import encrypt, decrypt
from .models import ChannelDelivery


ACTIVE = ('pending', 'processing', 'ready')
TERMINAL = ('sent', 'failed', 'expired', 'send_unknown')


def cleanup_deliveries():
    """由维护进程清理，停用渠道也受相同保留期限约束。"""
    now = timezone.now()
    rows = ChannelDelivery.objects.all()
    rows.filter(status='sending', expires_at__lte=now).update(status='send_unknown', error_code='send_interrupted')
    rows.filter(status__in=ACTIVE, expires_at__lte=now).update(status='expired', error_code='reply_expired')
    rows.filter(status__in=TERMINAL, received_at__lt=now - timedelta(days=1)).exclude(
        encrypted_payload='').update(encrypted_payload='', encrypted_answer='')
    rows.filter(status__in=TERMINAL, received_at__lt=now - timedelta(days=7)).delete()


class DeliveryStore:
    def __init__(self, channel_id):
        self.channel_id = channel_id

    @sync_to_async
    def stream(self, message_id):
        return ChannelDelivery.objects.get(channel_id=self.channel_id, message_id=message_id).stream_id

    @sync_to_async
    def accept(self, sender, message_id, text, frame, capacity):
        close_old_connections()
        rows = ChannelDelivery.objects.filter(channel_id=self.channel_id)
        if rows.filter(message_id=message_id).exists():
            return 'duplicate'
        if rows.filter(status__in=ACTIVE + ('sending',), expires_at__gt=timezone.now()).count() >= capacity:
            return 'full'
        now = timezone.now()
        rows.create(channel_id=self.channel_id, sender=sender, message_id=message_id,
            encrypted_payload=encrypt(json.dumps({'text': text, 'frame': frame}, ensure_ascii=False)),
            stream_id=uuid.uuid4().hex, expires_at=now + timedelta(seconds=240), next_attempt_at=now)
        return 'accepted'

    @sync_to_async
    def recover(self):
        close_old_connections()
        rows = ChannelDelivery.objects.filter(channel_id=self.channel_id)
        # 已进入最终发送阶段的记录无法证明平台是否收到，禁止盲目重发。
        rows.filter(status='sending').update(status='send_unknown', error_code='send_interrupted')
        rows.filter(status='processing').update(status='pending', next_attempt_at=timezone.now())

    @sync_to_async
    def due(self, limit, exclude_pks=()):
        close_old_connections()
        now = timezone.now()
        rows = ChannelDelivery.objects.filter(channel_id=self.channel_id)
        if limit <= 0:
            return []
        active = rows.filter(status__in=ACTIVE, expires_at__gt=now)
        # 在数据库中只取每位员工最早一条；退避和执行中的前序记录仍阻挡后序。
        earlier = active.filter(sender=OuterRef('sender')).filter(
            Q(received_at__lt=OuterRef('received_at')) |
            Q(received_at=OuterRef('received_at'), pk__lt=OuterRef('pk')))
        return list(active.filter(next_attempt_at__lte=now).exclude(pk__in=exclude_pks).annotate(
            has_earlier=Exists(earlier)).filter(has_earlier=False).order_by('received_at', 'pk')[:limit])

    @sync_to_async
    def update(self, pk, **values):
        close_old_connections()
        values['updated_at'] = timezone.now()
        ChannelDelivery.objects.filter(channel_id=self.channel_id, pk=pk).update(**values)

    @staticmethod
    def payload(row):
        return json.loads(decrypt(row.encrypted_payload))
