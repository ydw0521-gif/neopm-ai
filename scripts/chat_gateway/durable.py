"""管理台渠道的持久收件箱执行器；连接由外层 PostgreSQL 会话锁保护。"""
import asyncio
from datetime import timedelta
import uuid

from aiohttp import ClientSession, ClientTimeout
from django.utils import timezone

from ai.security import encrypt
from .gateway import AgentClient, AgentError
from .wecom import agent_sender, bounded_reply, parse_message


async def run_durable_channel(ws, bot_id, url, client_id, client_secret, users, store,
                              on_state=None, authorize=None, max_concurrency=2, max_pending=100):
    connected = asyncio.Event()
    running = {}
    scheduler = None
    wake = asyncio.Event()

    async def allowed(sender=None):
        return (sender is None or users is None or sender in users) and (not authorize or await authorize())

    @ws.on('authenticated')
    def authenticated():
        connected.set()
        wake.set()
        if on_state:
            on_state('connected')

    def disconnected(state):
        connected.clear()
        if on_state:
            on_state(state)

    ws.on('disconnected', lambda *_: disconnected('reconnecting'))
    ws.on('reconnecting', lambda *_: disconnected('reconnecting'))
    ws.on('error', lambda *_: disconnected('error'))

    async with ClientSession(timeout=ClientTimeout(total=300)) as http:
        agent = AgentClient(http, url, client_id, client_secret, 'wecom:' + bot_id)

        async def deliver(row):
            sending = False
            try:
                if not await allowed(row.sender):
                    await store.update(row.pk, status='failed', error_code='authorization_revoked')
                    return
                payload = store.payload(row)
                if row.status != 'ready':
                    await ws.reply_stream(payload['frame'], row.stream_id, '已收到，正在处理…', False)
                    await store.update(row.pk, status='processing', attempts=row.attempts + 1)

                    async def pin(conversation_id):
                        await store.update(row.pk, conversation_id=conversation_id)

                    answer = await agent.reply(agent_sender(payload['frame'], row.sender), row.message_id, payload['text'],
                        conversation_id=row.conversation_id, on_conversation=pin)
                    await store.update(row.pk, status='ready', encrypted_answer=encrypt(answer), error_code='')
                else:
                    from ai.security import decrypt
                    answer = decrypt(row.encrypted_answer)
                if timezone.now() >= row.expires_at:
                    await store.update(row.pk, status='expired', error_code='reply_expired')
                    return
                if not await allowed(row.sender):
                    await store.update(row.pk, status='failed', error_code='authorization_revoked')
                    return
                if not connected.is_set():
                    # 答案已保存，重连后只发送，不再调用 Agent。
                    return
                await store.update(row.pk, status='sending')
                sending = True
                await ws.reply_stream(payload['frame'], row.stream_id, bounded_reply(answer), True)
                await store.update(row.pk, status='sent', error_code='')
            except asyncio.CancelledError:
                raise
            except Exception as error:
                if sending:
                    await store.update(row.pk, status='send_unknown', error_code='send_unconfirmed')
                else:
                    code = error.code if isinstance(error, AgentError) else 'channel_request_failed'
                    # 已受理的运行只轮询恢复结果，不换请求号重新执行工具。
                    terminal = isinstance(error, AgentError) and error.status in (400, 401, 403, 404)
                    await store.update(row.pk, status='failed' if terminal else 'pending',
                        error_code=code[:64] if isinstance(code, str) and code.isascii() and code.replace('_', '').isalnum() else 'agent_error',
                        next_attempt_at=timezone.now() + timedelta(seconds=min(30, 5 * (row.attempts + 1))))

        async def poll():
            await store.recover()
            while True:
                await connected.wait()
                wake.clear()
                if await allowed():
                    available = max_concurrency - len(running)
                    rows = await store.due(available, exclude_pks=tuple(running)) if available > 0 else []
                    for row in rows:
                        if len(running) >= max_concurrency:
                            break
                        if row.pk not in running:
                            task = asyncio.create_task(deliver(row))
                            running[row.pk] = task
                            def completed(future, pk=row.pk):
                                running.pop(pk, None)
                                wake.set()
                                if not future.cancelled() and future.exception():
                                    # 存储失败时让外层监督器重建连接，不能静默丢弃。
                                    if scheduler:
                                        scheduler.cancel()
                            task.add_done_callback(completed)
                # Python 3.10 wait_for 在唤醒与取消同时发生时可能吞掉取消；
                # 显式管理等待任务，保证配置变更和服务关闭可以退出调度器。
                waiter = asyncio.create_task(wake.wait())
                try:
                    await asyncio.wait({waiter}, timeout=1)
                finally:
                    waiter.cancel()
                    await asyncio.gather(waiter, return_exceptions=True)

        @ws.on('message.text')
        async def on_text(frame):
            message = parse_message(frame, bot_id)
            if not message or not await allowed(message[0]):
                return
            sender, msgid, text = message
            if len(text) > 8000:
                await ws.reply_stream(frame, uuid.uuid4().hex, '消息过长，请分段发送。', True)
                return
            # 先落库，再确认接收；未成功落库的消息不会写入去重记录。
            result = await store.accept(sender, msgid, text, frame, max_pending)
            if result == 'full':
                await ws.reply_stream(frame, uuid.uuid4().hex, '当前排队已满，请稍后重新发送。', True)
            elif result == 'accepted':
                wake.set()
                await ws.reply_stream(frame, await store.stream(msgid), '已收到，正在排队处理…', False)

        try:
            await ws.connect()
            scheduler = asyncio.create_task(poll())
            await scheduler
        finally:
            ws.disconnect()
            if scheduler:
                scheduler.cancel()
            tasks = list(running.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, *([scheduler] if scheduler else []), return_exceptions=True)
            await asyncio.sleep(0)
