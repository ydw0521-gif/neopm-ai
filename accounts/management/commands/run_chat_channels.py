"""监督管理台配置的企业微信机器人。"""
import asyncio
import os
import signal
from pathlib import Path

from asgiref.sync import sync_to_async
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections, connection, connections
from django.utils import timezone

from accounts.models import ChatChannel
from accounts.channel_delivery import DeliveryStore
from ai.security import decrypt


POLL_SECONDS = 4
LOCK_KEY = 1046190301


def active_channels():
    return ChatChannel.objects.filter(client__is_active=True, client__tenant__is_active=True)


def load_channels(shard_index=0, shard_count=1):
    close_old_connections()
    return [row for row in active_channels().select_related('client').order_by('id') if row.pk % shard_count == shard_index]


def authorized(channel_id, revision):
    close_old_connections()
    return active_channels().filter(pk=channel_id, revision=revision).exists()


def report_channel(channel_id, revision, state):
    close_old_connections()
    active_channels().filter(pk=channel_id, revision=revision).update(
        connection_state=state, reported_at=timezone.now())


class ChannelRun:
    def __init__(self, channel, runner, ws_builder, url, receipts_dir):
        self.revision = channel.revision
        self.state = 'connecting'
        self.lease = None
        self.owned = False
        self.task = asyncio.create_task(self.run(channel, runner, ws_builder, url, receipts_dir))

    async def run(self, channel, runner, ws_builder, url, receipts_dir):
        def state_changed(state):
            self.state = state

        async def allowed():
            try:
                if self.lease:
                    await sync_to_async(self.check_lease)()
                return await sync_to_async(authorized)(channel.pk, channel.revision)
            except DatabaseError:
                return False

        # 每个机器人使用独立数据库会话锁，跨进程避免重复连接。
        lease = None
        def acquire():
            from django.db import DEFAULT_DB_ALIAS
            db = connections[DEFAULT_DB_ALIAS]
            if db.vendor != 'postgresql':
                return None
            import psycopg2
            params = db.get_connection_params()
            params['connect_timeout'] = 5
            session = psycopg2.connect(**params)
            session.autocommit = True
            with session.cursor() as cursor:
                cursor.execute('SELECT pg_try_advisory_lock(%s, %s)', [LOCK_KEY, channel.pk])
                obtained = cursor.fetchone()[0]
            if not obtained:
                session.close()
                raise RuntimeError('Channel already owned')
            return session

        try:
            lease = await sync_to_async(acquire)()
            self.lease = lease
            self.owned = True
            ws = ws_builder(channel.bot_id, decrypt(channel.bot_secret))
            await runner(ws, channel.bot_id, url, str(channel.client_id),
                decrypt(channel.client_secret),
                set(channel.allowed_users) if channel.access_mode == 'allowlist' else None,
                receipts_dir / f'wecom-{channel.pk}.sqlite3', on_state=state_changed, authorize=allowed,
                max_concurrency=channel.client.max_concurrency, max_pending=channel.client.max_pending,
                delivery_store=DeliveryStore(channel.pk))
        except Exception:
            self.state = 'error'
        finally:
            self.owned = False
            if lease:
                await sync_to_async(lease.close)()

    def check_lease(self):
        if self.lease:
            with self.lease.cursor() as cursor:
                cursor.execute('SELECT 1')


async def supervise(runner, ws_builder, url, receipts_dir, stop, shard_index=0, shard_count=1):
    running = {}
    try:
        while not stop.is_set():
            try:
                channels = {row.pk: row for row in await sync_to_async(load_channels)(shard_index, shard_count)}
                retired = [running.pop(pk).task for pk in list(running)
                           if pk not in channels or channels[pk].revision != running[pk].revision]
                for task in retired:
                    task.cancel()
                if retired:
                    await asyncio.gather(*retired, return_exceptions=True)
                for key, channel in channels.items():
                    if key in running and running[key].task.done():
                        running.pop(key)
                    if key not in running:
                        running[key] = ChannelRun(channel, runner, ws_builder, url, receipts_dir)
                    run = running[key]
                    if run.owned:
                        try:
                            await sync_to_async(run.check_lease)()
                        except Exception:
                            run.task.cancel()
                            await asyncio.gather(run.task, return_exceptions=True)
                            continue
                        await sync_to_async(report_channel)(key, run.revision, run.state)
            except DatabaseError:
                # 已连接的渠道在派发消息前还会复核数据库授权。
                pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
            except asyncio.TimeoutError:
                pass
    finally:
        for run in running.values():
            run.task.cancel()
        await asyncio.gather(*(run.task for run in running.values()), return_exceptions=True)


class Command(BaseCommand):
    help = '在独立进程中运行由渠道接入页面管理的企业微信长连接。'

    def add_arguments(self, parser):
        parser.add_argument('--shard-index', type=int, default=0)
        parser.add_argument('--shard-count', type=int, default=1)

    def handle(self, *args, **options):
        if options['shard_count'] < 1 or not 0 <= options['shard_index'] < options['shard_count']:
            raise CommandError('分片序号必须处于 0 到 shard-count - 1。')
        try:
            from aibot import WSClient, WSClientOptions
            from scripts.chat_gateway.wecom import ChannelLogger, run_channel, validate_url
        except ImportError:
            raise CommandError('请在渠道进程的 Python 环境安装 scripts/chat_gateway/requirements.txt。') from None

        url = os.environ.get('NEOPM_AI_URL', '').strip()
        try:
            validate_url(url)
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        receipts_dir = Path(os.environ.get('NEOPM_CHANNEL_DATA_DIR', '.local/chat-channels'))
        receipts_dir.mkdir(parents=True, exist_ok=True)

        def ws_builder(bot_id, secret):
            return WSClient(WSClientOptions(bot_id=bot_id, secret=secret,
                max_reconnect_attempts=-1, logger=ChannelLogger()))

        async def run():
            stop = asyncio.Event()
            loop = asyncio.get_running_loop()
            if os.name != 'nt':
                loop.add_signal_handler(signal.SIGTERM, stop.set)
            await supervise(run_channel, ws_builder, url, receipts_dir, stop, options['shard_index'], options['shard_count'])

        self.stdout.write('渠道进程已启动。')
        try:
            asyncio.run(run())
        except KeyboardInterrupt:
            pass
        finally:
            connection.close()
