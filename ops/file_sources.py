"""按配置只读查询日志文件；不导入业务库，不允许页面越过部署授权的根目录。"""
import fnmatch
import json
import os
import re
import stat
import time
from datetime import datetime, timezone as dt_timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils.dateparse import parse_datetime

MAX_FILES = 100
MAX_ENTRIES = 10000
MAX_BYTES = 8 * 1024 * 1024
TAIL_BYTES = 1024 * 1024
MAX_EVENT = 65536
MAX_SECONDS = 3
STAMP = re.compile(r'^\[?(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?(?:Z|[+-]\d{2}:?\d{2})?)')
LEVEL = re.compile(r'\b(DEBUG|INFO|WARN(?:ING)?|ERROR|FATAL|CRITICAL)\b', re.I)


class FileSourceError(ValueError):
    pass


def allowed_roots():
    raw = getattr(settings, 'OPS_LOG_ALLOWED_ROOTS', '[]')
    try:
        roots = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(roots, list) or any(not isinstance(p, str) or not Path(p).is_absolute() for p in roots):
            raise ValueError()
        return [Path(p).resolve(strict=True) for p in roots]
    except (ValueError, TypeError, OSError):
        raise FileSourceError('日志根目录配置不可用，请由部署管理员设置可访问的 OPS_LOG_ALLOWED_ROOTS。') from None


def directory_path(value):
    path = Path(value)
    if not path.is_absolute():
        raise FileSourceError('请填写日志后端可访问的绝对目录。')
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_dir() or not any(resolved.is_relative_to(root) for root in allowed_roots()):
            raise FileSourceError('目录不在允许的日志根目录内，或不是有效目录。')
        # 固定目录自身的真实路径；文件读取时仍重新验证。
        return resolved
    except OSError:
        raise FileSourceError('目录不存在或没有读取权限；Docker 部署请先只读挂载目录。') from None


def validate_pattern(value):
    if not value or len(value) > 120 or any(c in value for c in ('/', '\\', '\x00')) or value in ('.', '..'):
        raise FileSourceError('文件匹配只支持当前目录的文件名，例如 *.log 或 app.log*。')
    return value


def _stamp(value, zone):
    if not isinstance(value, str) or len(value) > 80:
        return None
    try:
        parsed = parse_datetime(value.replace(',', '.'))
        if parsed is not None:
            return parsed.replace(tzinfo=zone) if parsed.tzinfo is None else parsed
    except (ValueError, OverflowError):
        pass
    return None


def _event(text, fallback, source, filename):
    from .central import event_data
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    zone = ZoneInfo(source.get('timezone', 'Asia/Hong_Kong'))
    created = None
    if isinstance(payload, dict):
        for key in ('created_at', 'timestamp', 'time', '@timestamp'):
            created = _stamp(payload.get(key), zone)
            if created:
                break
        payload.setdefault('message', payload.get('msg', text))
        payload['level'] = str(payload.get('level', payload.get('levelname', 'INFO'))).upper()
    else:
        match = STAMP.match(text)
        created = _stamp(match.group(1), zone) if match else None
        level = LEVEL.search(text.split('\n', 1)[0])
        payload = {'message': text, 'level': level.group(1).upper() if level else 'INFO', 'category': 'system'}
    payload['level'] = {'WARN': 'WARNING', 'FATAL': 'CRITICAL'}.get(payload['level'], payload['level'])
    stamp = created or datetime.fromtimestamp(fallback, dt_timezone.utc)
    delta = stamp.astimezone(dt_timezone.utc) - datetime(1970, 1, 1, tzinfo=dt_timezone.utc)
    nanos = str((delta.days * 86400 + delta.seconds) * 10**9 + delta.microseconds * 1000)
    result = event_data(nanos, json.dumps(payload, ensure_ascii=False), {'service_name': source['service']}, source)
    result.update(filename=filename, timestamp_source='log' if created else 'file_mtime')
    return result


def _matches(event, values):
    if values.get('q') and values['q'].casefold() not in json.dumps(event['payload'], ensure_ascii=False).casefold():
        return False
    for key in ('level', 'category', 'service', 'request_id', 'task_id'):
        if values.get(key) and str(values[key]) != str(event.get(key)):
            return False
    return not values.get('problems') or event['level'] in ('WARNING', 'ERROR', 'CRITICAL')


def read_files(source, values, start, end, limit=100):
    directory = directory_path(source['directory'])
    pattern = validate_pattern(source['pattern'])
    deadline = time.monotonic() + MAX_SECONDS
    files = []
    incomplete = False
    # 不递归，不跟随符号链接；也不打开目录、FIFO、设备或 socket。
    try:
        with os.scandir(directory) as entries:
            for count, entry in enumerate(entries):
                if count >= MAX_ENTRIES or time.monotonic() > deadline:
                    incomplete = True
                    break
                if not fnmatch.fnmatchcase(entry.name, pattern) or entry.is_symlink() or entry.name.endswith(('.gz', '.zip', '.bz2', '.xz')):
                    continue
                # Windows DirEntry 缓存的 st_ino 可能为 0，完整 stat 才能与 fstat 比对。
                info = os.stat(entry.path, follow_symlinks=False)
                if stat.S_ISREG(info.st_mode):
                    files.append((info.st_mtime_ns, entry.name, info))
        files.sort(key=lambda item: (item[0], item[1]), reverse=True)
        matched_files = len(files)
        incomplete |= len(files) > MAX_FILES
        files = files[:MAX_FILES]
        items = []
        read_bytes = scanned = 0
        for _, name, before in files:
            if read_bytes >= MAX_BYTES or time.monotonic() > deadline:
                incomplete = True
                break
            candidate = directory / name
            # 打开前验证真实路径，打开后校验 inode/device，拒绝扫描后被替换的文件。
            if candidate.is_symlink() or candidate.resolve(strict=True).parent != directory:
                raise FileSourceError('日志文件已变更，请重试。')
            fd = os.open(candidate, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0))
            with os.fdopen(fd, 'rb') as handle:
                current = os.fstat(handle.fileno())
                # Linux 在同目录 unlink 后常复用刚释放的 inode，仅比对 dev/ino 挡不住“扫描后被替换”。
                # 日志只增不减：体积比扫描时小说明不是同一份内容，按旧大小算出的尾部偏移已不可信。
                # 残余限制：替换文件更大且复用同一 inode 时，stat 层面无从分辨。
                if (not stat.S_ISREG(current.st_mode)
                        or (before.st_ino, before.st_dev) != (current.st_ino, current.st_dev)
                        or current.st_size < before.st_size):
                    raise FileSourceError('日志文件轮转中，请重试。')
                size = min(current.st_size, TAIL_BYTES, MAX_BYTES - read_bytes)
                offset = max(0, current.st_size - size)
                handle.seek(offset)
                body = handle.read(size)
                read_bytes += len(body)
                scanned += 1
                incomplete |= offset > 0
                if offset:
                    body = body.partition(b'\n')[2]  # 避免把半行当作完整记录。
                # 活跃文件尚未写完的最后一行留待下一次刷新。
                if body and not body.endswith(b'\n'):
                    body = body.rpartition(b'\n')[0]
                    incomplete = True
            text = body.decode(source.get('encoding', 'utf-8'), errors='replace').lstrip('\ufeff')
            pending = ''
            def append(record):
                nonlocal incomplete
                if len(record) > MAX_EVENT:
                    incomplete = True
                    return
                event = _event(record, current.st_mtime, source, name)
                if start <= datetime.fromisoformat(event['created_at']) <= end and _matches(event, values):
                    items.append(event)
            for line in text.splitlines():
                if time.monotonic() > deadline:
                    incomplete = True
                    break
                if not line.strip():
                    continue
                # 缩进堆栈、Traceback 和 Java 异常后续行附在前一条记录。
                continuation = line[0].isspace() or line.startswith(('Traceback ', 'Caused by:', '... '))
                if pending and continuation and len(pending) + len(line) < MAX_EVENT:
                    pending += '\n' + line
                else:
                    if pending:
                        append(pending)
                    pending = line
            if pending:
                append(pending)
        items.sort(key=lambda item: int(item['timestamp']), reverse=True)
        return {'items': items[:limit], 'has_more': len(items) > limit, 'scan_truncated': incomplete,
                'scanned_files': scanned, 'matched_files': matched_files, 'read_bytes': read_bytes,
                'timestamp_note': '无可识别时间的记录使用文件修改时间。'}
    except (OSError, UnicodeError) as error:
        raise FileSourceError('日志目录或文件无法读取，请检查挂载、权限和文件轮转状态。') from error
