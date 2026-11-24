"""Enterprise WeChat long-connection adapter for the Agent API."""
import argparse
import asyncio
import os
import json
import re
import secrets
import uuid
from urllib.parse import urlsplit

from aiohttp import ClientSession, ClientTimeout

if __package__:
    from .gateway import AgentClient, AgentError, MessageReceipts
else:
    from gateway import AgentClient, AgentError, MessageReceipts


def require_env(name):
    value = os.environ.get(name, '').strip()
    if not value:
        raise SystemExit(f'缺少环境变量 {name}')
    return value


class ChannelLogger:
    # SDK debug frames can include the bot secret or chat text.
    def debug(self, *args):
        pass

    def info(self, *args):
        pass

    def warn(self, *args):
        print('企业微信连接告警。', flush=True)

    def error(self, *args):
        print('企业微信连接或消息操作失败。', flush=True)


def parse_message(frame, bot_id):
    body = frame.get('body') or {}
    if not isinstance(body, dict) or body.get('aibotid') != bot_id or body.get('chattype') not in ('single', 'group'):
        return None
    sender = (body.get('from') or {}).get('userid')
    msgid = body.get('msgid')
    text = (body.get('text') or {}).get('content')
    if not isinstance(sender, str) or not sender or len(sender) > 128 or any(not char.isprintable() or char.isspace() for char in sender):
        return None
    if not isinstance(msgid, str) or not msgid or len(msgid) > 256:
        return None
    if not isinstance(text, str) or not text.strip():
        return None
    if body['chattype'] == 'group':
        chat_id = body.get('chatid')
        # 只接受长连接发给本机器人的回调；平台负责路由实际 @ 的目标。
        # 额外要求正文包含独立 @ 标记，不根据普通文字中的名字触发。
        if (frame.get('cmd') != 'aibot_msg_callback' or not isinstance(chat_id, str) or
                not 1 <= len(chat_id) <= 256 or any(not c.isprintable() or c.isspace() for c in chat_id)):
            return None
        mention = re.search(r'(?<!\S)@[^\s@]+(?=\s|$)', text)
        if mention is None:
            return None
        text = (text[:mention.start()] + text[mention.end():]).strip()
        if not text:
            return None
    return sender, msgid, text.strip()


def agent_sender(frame, sender):
    """保留真实 sender 用于白名单；群会话另用隔离身份，私聊身份保持不变。"""
    body = frame.get('body') or {}
    if body.get('chattype') == 'group':
        scope = json.dumps([body['chatid'], sender], ensure_ascii=False)
        return 'group:' + uuid.uuid5(uuid.NAMESPACE_URL, scope).hex
    return sender


def bounded_reply(text):
    raw = text.encode('utf-8')
    if len(raw) <= 4000:
        return text
    return raw[:3900].decode('utf-8', errors='ignore') + '\n（回复过长，已截取。）'


async def discover_user(ws, bot_id):
    confirmed = asyncio.Event()
    code = '绑定-' + secrets.token_hex(4)

    @ws.on('authenticated')
    def authenticated():
        print(f'请在企业微信单聊向机器人发送：{code}', flush=True)

    @ws.on('message.text')
    def discover(frame):
        message = parse_message(frame, bot_id)
        if not confirmed.is_set() and message and message[2] == code:
            print(f'WECHAT_ALLOWED_USERS = {message[0]}', flush=True)
            confirmed.set()

    try:
        await ws.connect()
        await asyncio.wait_for(confirmed.wait(), timeout=180)
    except asyncio.TimeoutError:
        raise SystemExit('180 秒内未收到验证码。请确认使用范围和机器人单聊后重试。') from None
    finally:
        ws.disconnect()


async def main(discover=False):
    from aibot import WSClient, WSClientOptions

    bot_id = require_env('WECHAT_BOT_ID')
    bot_secret = require_env('WECHAT_BOT_SECRET')
    ws = WSClient(WSClientOptions(bot_id=bot_id, secret=bot_secret, max_reconnect_attempts=-1,
                                  logger=ChannelLogger()))
    if discover:
        await discover_user(ws, bot_id)
        return
    access_mode = os.environ.get('WECHAT_ACCESS_MODE', 'allowlist').strip()
    if access_mode not in ('platform', 'allowlist'):
        raise SystemExit('WECHAT_ACCESS_MODE 仅支持 platform 或 allowlist。')
    users = set(require_env('WECHAT_ALLOWED_USERS').split()) if access_mode == 'allowlist' else None
    await run_channel(ws, bot_id, require_env('NEOPM_AI_URL'), require_env('NEOPM_AI_CLIENT_ID'),
        require_env('NEOPM_AI_CLIENT_SECRET'), users, require_env('NEOPM_CHAT_RECEIPTS_DB'))


def validate_url(url):
    target = urlsplit(url)
    local_http = target.scheme == 'http' and target.hostname in ('127.0.0.1', '::1', 'localhost')
    if not target.hostname or target.username or target.password or target.query or target.fragment or (
            target.scheme != 'https' and not local_http):
        raise ValueError('NEOPM_AI_URL 需使用 HTTPS，本机回环地址可使用 HTTP。')


async def run_channel(ws, bot_id, url, client_id, client_secret, users, receipts_path, on_state=None, authorize=None, max_concurrency=2, max_pending=100, delivery_store=None):
    validate_url(url)
    if delivery_store is not None:
        from .durable import run_durable_channel
        return await run_durable_channel(ws, bot_id, url, client_id, client_secret, users, delivery_store,
            on_state=on_state, authorize=authorize, max_concurrency=max_concurrency, max_pending=max_pending)
    receipts = MessageReceipts(receipts_path)
    slots = asyncio.Semaphore(max_concurrency)
    senders = {}
    pending = set()
    handlers = set()

    async with ClientSession(timeout=ClientTimeout(total=300)) as http:
        agent = AgentClient(http, url, client_id, client_secret, 'wecom:' + bot_id)

        @ws.on('authenticated')
        def authenticated():
            print('企业微信机器人已连接。', flush=True)
            if on_state:
                on_state('connected')

        if on_state:
            ws.on('disconnected', lambda *_: on_state('reconnecting'))
            ws.on('reconnecting', lambda *_: on_state('reconnecting'))
            ws.on('error', lambda *_: on_state('error'))

        async def process(frame, sender, msgid, text, stream, previous, finished):
            task = asyncio.current_task()
            handlers.add(task)
            try:
                await ws.reply_stream(frame, stream, '已收到，正在排队处理…', False)
                # 同一员工的消息按收到顺序处理，不并发修改会话。
                if previous:
                    await asyncio.wait_for(asyncio.shield(previous), timeout=45)
                await asyncio.wait_for(slots.acquire(), timeout=45)
                try:
                    if authorize and not await authorize():
                        return
                    answer = await agent.reply(agent_sender(frame, sender), msgid, text)
                finally:
                    slots.release()
                if not authorize or await authorize():
                    await ws.reply_stream(frame, stream, bounded_reply(answer), True)
            except asyncio.TimeoutError:
                await ws.reply_stream(frame, stream, '等待处理超时，请稍后重新发送。', True)
            except AgentError as error:
                print(f'助手 API 请求失败（HTTP {error.status}）。', flush=True)
                await ws.reply_stream(frame, stream, '助手请求失败，请稍后重试。', True)
            except Exception:
                print('助手请求或消息回复失败。', flush=True)
                try:
                    await ws.reply_stream(frame, stream, '消息处理失败，请稍后重试。', True)
                except Exception:
                    pass
            finally:
                if not finished.done():
                    if previous and not previous.done():
                        previous.add_done_callback(lambda _: finished.set_result(None) if not finished.done() else None)
                    else:
                        finished.set_result(None)
                def forget(_):
                    if senders.get(sender) is finished:
                        senders.pop(sender, None)
                if finished.done():
                    forget(finished)
                else:
                    finished.add_done_callback(forget)
                pending.discard(msgid)
                handlers.discard(task)

        @ws.on('message.text')
        async def on_text(frame):
            message = parse_message(frame, bot_id)
            if message is None or (users is not None and message[0] not in users):
                return
            if authorize and not await authorize():
                return
            sender, msgid, text = message
            stream = uuid.uuid4().hex
            if msgid in pending:
                return
            if len(text) > 8000:
                await ws.reply_stream(frame, stream, '消息过长，请分段发送。', True)
                return
            if len(pending) >= max_pending:
                await ws.reply_stream(frame, stream, '当前排队已满，请稍后重新发送。', True)
                return
            if not receipts.claim(f'{bot_id}:{msgid}'):
                return
            pending.add(msgid)
            previous = senders.get(sender)
            finished = asyncio.get_running_loop().create_future()
            senders[sender] = finished
            await process(frame, sender, msgid, text, stream, previous, finished)

        try:
            await ws.connect()
            await asyncio.Event().wait()
        finally:
            ws.disconnect()
            for task in list(handlers):
                task.cancel()
            if handlers:
                await asyncio.gather(*list(handlers), return_exceptions=True)
            # 让 SDK 调度关闭 WebSocket，再由监督进程创建新连接。
            await asyncio.sleep(0)
            receipts.db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='企业微信机器人接入')
    parser.add_argument('--discover-user', action='store_true', help='用一次性验证码获取测试成员 userid')
    try:
        asyncio.run(main(discover=parser.parse_args().discover_user))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
