import asyncio
from datetime import timedelta
import importlib.util
import uuid
from unittest import skipUnless
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.test import TestCase
from django.utils import timezone

from ai.security import decrypt, encrypt
from .channel_delivery import DeliveryStore, cleanup_deliveries
from .models import ChannelDelivery, ChatChannel, IntegrationClient, Tenant


class DeliveryStoreTests(TestCase):
    def setUp(self):
        tenant = Tenant.objects.create(name='delivery')
        client = IntegrationClient.objects.create(name='channel', tenant=tenant)
        self.channel = ChatChannel.objects.create(client=client, bot_id='bot')
        self.store = DeliveryStore(self.channel.pk)

    def accept(self, message='one', sender='employee', capacity=100):
        return async_to_sync(self.store.accept)(sender, message, '敏感问题', {'headers': {'req_id': message}}, capacity)

    def test_encrypted_inbox_and_duplicate_does_not_overwrite(self):
        self.assertEqual(self.accept(), 'accepted')
        self.assertEqual(self.accept(), 'duplicate')
        row = ChannelDelivery.objects.get()
        self.assertNotIn('敏感问题', row.encrypted_payload)
        self.assertEqual(self.store.payload(row)['text'], '敏感问题')
        self.assertEqual(row.channel.client.tenant_id, self.channel.client.tenant_id)

    def test_capacity_does_not_consume_deduplication_key(self):
        self.accept()
        self.assertEqual(self.accept('two', capacity=1), 'full')
        ChannelDelivery.objects.update(status='sent')
        self.assertEqual(self.accept('two', capacity=1), 'accepted')

    def test_restart_preserves_answer_and_quarantines_uncertain_send(self):
        for name in ('processing', 'ready', 'sending', 'sent'):
            self.accept(name, name)
            ChannelDelivery.objects.filter(message_id=name).update(status=name, encrypted_answer=encrypt('答案'))
        async_to_sync(self.store.recover)()
        states = dict(ChannelDelivery.objects.values_list('message_id', 'status'))
        self.assertEqual(states, {'processing': 'pending', 'ready': 'ready', 'sending': 'send_unknown', 'sent': 'sent'})

    def test_backoff_blocks_later_message_from_same_sender(self):
        self.accept('one')
        self.accept('two')
        self.accept('three', 'other')
        ChannelDelivery.objects.filter(message_id='one').update(next_attempt_at=timezone.now() + timedelta(seconds=30))
        self.assertEqual([r.message_id for r in async_to_sync(self.store.due)(100)], ['three'])

    def test_expiry_and_retention(self):
        self.accept()
        ChannelDelivery.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(async_to_sync(self.store.due)(100), [])
        cleanup_deliveries()
        self.assertEqual(ChannelDelivery.objects.get().status, 'expired')
        ChannelDelivery.objects.update(received_at=timezone.now() - timedelta(days=2))
        cleanup_deliveries()
        self.assertEqual(ChannelDelivery.objects.get().encrypted_payload, '')
        ChannelDelivery.objects.update(received_at=timezone.now() - timedelta(days=8))
        cleanup_deliveries()
        self.assertFalse(ChannelDelivery.objects.exists())

    def test_channel_scope(self):
        self.accept()
        other = DeliveryStore(self.channel.pk + 1)
        async_to_sync(other.update)(ChannelDelivery.objects.get().pk, status='sent')
        self.assertEqual(async_to_sync(other.due)(100), [])
        self.assertEqual(ChannelDelivery.objects.get().status, 'pending')

    def test_due_fetches_only_free_slots_in_one_query(self):
        for index in range(12):
            self.accept(str(index), f'user-{index}')
        first = ChannelDelivery.objects.order_by('pk').first()
        with self.assertNumQueries(1):
            rows = async_to_sync(self.store.due)(3, exclude_pks=(first.pk,))
        self.assertEqual(len(rows), 3)
        self.assertNotIn(first.pk, [row.pk for row in rows])

    def test_running_predecessor_blocks_its_sender_but_not_others(self):
        self.accept('one')
        self.accept('two')
        self.accept('three', 'other')
        first = ChannelDelivery.objects.get(message_id='one')
        ChannelDelivery.objects.filter(pk=first.pk).update(status='processing')
        rows = async_to_sync(self.store.due)(8, exclude_pks=(first.pk,))
        self.assertEqual([row.message_id for row in rows], ['three'])


@skipUnless(importlib.util.find_spec('aiohttp'), '需安装 scripts/chat_gateway/requirements.txt')
class DurableRunnerTests(TestCase):
    def test_eight_users_run_concurrently_and_completed_slots_refill(self):
        from scripts.chat_gateway.durable import run_durable_channel
        from types import SimpleNamespace

        async def exercise():
            events = {}
            all_done = asyncio.Event()
            eight_entered = asyncio.Event()
            release = asyncio.Event()
            rows = [SimpleNamespace(pk=i, status='pending', sender=f'user-{i}', message_id=str(i),
                attempts=0, conversation_id=None, encrypted_answer='', stream_id=str(i),
                expires_at=timezone.now() + timedelta(seconds=200)) for i in range(24)]
            active, peak, completed = 0, 0, 0

            class WS:
                def on(self, name, callback=None):
                    if callback:
                        events[name] = callback
                        return callback
                    def decorate(fn):
                        events[name] = fn
                        return fn
                    return decorate
                async def connect(self):
                    events['authenticated']()
                def disconnect(self):
                    pass
                async def reply_stream(self, *args):
                    pass

            async def due(limit, exclude_pks=()):
                return [row for row in rows if row.status in ('pending', 'ready') and row.pk not in exclude_pks][:limit]

            async def update(pk, **values):
                nonlocal completed
                for key, value in values.items():
                    setattr(rows[pk], key, value)
                if values.get('status') == 'sent':
                    completed += 1
                    if completed == len(rows):
                        all_done.set()

            async def reply(*args, **kwargs):
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                if active == 8:
                    eight_entered.set()
                try:
                    await release.wait()
                    await asyncio.sleep(0)
                    await kwargs['on_conversation'](str(uuid.uuid4()))
                    return '答案'
                finally:
                    active -= 1

            store = SimpleNamespace(recover=AsyncMock(), due=due, update=update,
                payload=lambda _: {'text': '问题', 'frame': {'headers': {'req_id': 'r'}}})
            with patch('scripts.chat_gateway.durable.AgentClient') as factory:
                factory.return_value.reply = AsyncMock(side_effect=reply)
                task = asyncio.create_task(run_durable_channel(WS(), 'bot', 'http://localhost', 'id', 'secret',
                    None, store, max_concurrency=8))
                try:
                    await asyncio.wait_for(eight_entered.wait(), 2)
                    self.assertEqual(peak, 8)
                    release.set()
                    # 24 条分三批填满槽位，无须等待每批一秒轮询。
                    await asyncio.wait_for(all_done.wait(), 0.8)
                    self.assertEqual(peak, 8)
                    self.assertTrue(all(row.status == 'sent' for row in rows))
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        async_to_sync(exercise)()

    async def exercise(self, status='pending', send_error=False):
        from scripts.chat_gateway.durable import run_durable_channel
        from types import SimpleNamespace
        row = SimpleNamespace(pk=1, status=status, sender='employee', message_id='m', attempts=0,
            conversation_id=uuid.uuid4(), encrypted_answer=encrypt('已保存答案'), stream_id='stream',
            expires_at=timezone.now() + timedelta(seconds=200))
        store = SimpleNamespace(recover=AsyncMock(), due=AsyncMock(side_effect=lambda *_, **kw: [row]),
            update=AsyncMock(), payload=lambda _: {'text': '问题', 'frame': {'headers': {'req_id': 'r'}}})
        finished = asyncio.Event()
        events = {}
        class WS:
            def on(self, name, callback=None):
                if callback:
                    events[name] = callback
                    return callback
                def decorate(fn):
                    events[name] = fn
                    return fn
                return decorate
            async def connect(self):
                events['authenticated']()
            def disconnect(self):
                pass
            async def reply_stream(self, frame, stream, text, final):
                if final and send_error:
                    raise TimeoutError('ack unknown')
        async def update(pk, **values):
            for key, value in values.items():
                setattr(row, key, value)
            if values.get('status') in ('sent', 'send_unknown'):
                finished.set()
        store.update.side_effect = update
        with patch('scripts.chat_gateway.durable.AgentClient') as factory:
            agent = factory.return_value
            async def reply(*args, **kwargs):
                await kwargs['on_conversation'](str(row.conversation_id))
                return '新答案'
            agent.reply = AsyncMock(side_effect=reply)
            task = asyncio.create_task(run_durable_channel(WS(), 'bot', 'http://localhost', 'id', 'secret', None, store))
            try:
                await asyncio.wait_for(finished.wait(), 3)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            return row, agent

    def test_ready_answer_is_sent_without_calling_agent(self):
        row, agent = async_to_sync(self.exercise)('ready')
        agent.reply.assert_not_awaited()
        self.assertEqual(row.status, 'sent')

    def test_pending_pins_conversation_and_saves_answer(self):
        row, agent = async_to_sync(self.exercise)()
        agent.reply.assert_awaited_once()
        self.assertEqual(decrypt(row.encrypted_answer), '新答案')
        self.assertEqual(row.status, 'sent')

    def test_uncertain_send_is_not_retried(self):
        row, agent = async_to_sync(self.exercise)('ready', True)
        agent.reply.assert_not_awaited()
        self.assertEqual(row.status, 'send_unknown')

    def test_agent_recovery_polls_original_conversation_without_reposting_elsewhere(self):
        from scripts.chat_gateway.gateway import AgentClient, AgentError
        async def exercise():
            agent = AgentClient(None, 'http://localhost', 'id', 'secret', 'wecom:bot')
            user_id = uuid.uuid5(uuid.NAMESPACE_URL, 'wecom:bot:employee')
            request_id = str(uuid.uuid5(user_id, 'message'))
            agent.request = AsyncMock(side_effect=[AgentError(409, 'message_already_received'),
                {'messages': [{'id': request_id, 'role': 'user'},
                              {'id': 'answer', 'role': 'assistant', 'content': '恢复的答案'}]}])
            pin = AsyncMock()
            answer = await agent.reply('employee', 'message', '问题', conversation_id='original', on_conversation=pin)
            self.assertEqual(answer, '恢复的答案')
            pin.assert_awaited_once_with('original')
            self.assertEqual([call.args[:2] for call in agent.request.await_args_list],
                [('POST', 'conversations/original/messages/'), ('GET', 'conversations/original/')])
        async_to_sync(exercise)()

    def test_agent_pins_conversation_before_submitting_question(self):
        from scripts.chat_gateway.gateway import AgentClient
        async def exercise():
            agent = AgentClient(None, 'http://localhost', 'id', 'secret', 'wecom:bot')
            user_id = uuid.uuid5(uuid.NAMESPACE_URL, 'wecom:bot:employee')
            request_id = str(uuid.uuid5(user_id, 'message'))
            pinned = []
            async def request(method, path, user, body=None):
                if method == 'GET':
                    return [{'id': 'existing'}]
                self.assertEqual(pinned, ['existing'])
                return {'messages': [{'id': request_id, 'role': 'user'},
                    {'id': 'answer', 'role': 'assistant', 'content': '答案'}]}
            async def pin(value):
                pinned.append(value)
            agent.request = request
            self.assertEqual(await agent.reply('employee', 'message', '问题', on_conversation=pin), '答案')
        async_to_sync(exercise)()
