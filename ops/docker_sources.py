"""同机 Docker Engine 只读适配：仅查询版本、容器列表与 stdout/stderr。"""
import http.client
import json
import re
import socket
import struct
import time
from datetime import datetime, timezone as dt_timezone
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.utils.dateparse import parse_datetime

from .exchanges import capture_exchange, clean_text

IDENTIFIER = re.compile(r'[a-f0-9]{12,64}\Z')
STAMP = re.compile(r'^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2}) (.*)$')
MAX_CONTAINERS = 20
TAIL = 2000
MAX_BYTES = 8 * 1024 * 1024


def event_data(timestamp, line, labels, system):
    if not str(timestamp).isdigit() or len(str(timestamp)) > 20 or not isinstance(line, str):
        raise ValueError('invalid_log')
    stamp = int(timestamp)
    seconds, nanos = divmod(stamp, 10 ** 9)
    created = datetime.fromtimestamp(seconds, dt_timezone.utc).replace(microsecond=nanos // 1000).isoformat()
    text = clean_text(line[:262144])
    try:
        payload = json.loads(text)
        if not isinstance(payload, dict):
            payload = {'message': text}
    except ValueError:
        payload = {'message': text, 'category': 'system'}
    payload.setdefault('message', payload.get('msg', text))
    level = str(payload.get('level', payload.get('levelname', ''))).upper()
    if not level:
        match = re.search(r'\b(DEBUG|INFO|WARN(?:ING)?|ERROR|FATAL|CRITICAL)\b', text.split('\n', 1)[0], re.I)
        level = match.group(1).upper() if match else 'INFO'
    payload['level'] = {'WARN': 'WARNING', 'FATAL': 'CRITICAL'}.get(level, level)
    # 复用现有脱敏与限长规则；授权、Cookie、Key 及思考内容不能出现在页面。
    safe = capture_exchange(response={'body': payload})['response']['body']
    safe = safe if isinstance(safe, dict) else {'message': str(safe)}
    metadata = safe.get('metadata') if isinstance(safe.get('metadata'), dict) else {}
    def short(key, fallback='', maximum=500):
        value = safe.get(key, metadata.get(key, fallback))
        return str(value)[:maximum] if value is not None else fallback
    return {'timestamp': str(timestamp), 'created_at': created, 'system': system['id'],
        'service': clean_text(str(labels.get('service_name', '未标注')))[:100],
        'level': short('level', 'INFO', 16), 'category': short('category', 'system', 30),
        'step_label': short('step_label', '系统运行', 100), 'event_code': short('event_code', '', 100),
        'message': short('message', text), 'request_id': short('request_id', '', 80),
        'task_id': short('task_id', '', 80), 'payload': safe}


def _matches(event, values):
    if values.get('q') and values['q'].casefold() not in json.dumps(event['payload'], ensure_ascii=False).casefold():
        return False
    # External systems have no shared category taxonomy. Preserve their category
    # for display, but never hide records based on AI-specific categories.
    for key in ('level', 'service', 'request_id', 'task_id'):
        if values.get(key) and str(values[key]) != str(event.get(key)):
            return False
    return not values.get('problems') or event['level'] in ('WARNING', 'ERROR', 'CRITICAL')


class DockerSourceError(ValueError):
    pass


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__('localhost', timeout=timeout)
        self.socket_path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.socket_path)


class DockerClient:
    def __init__(self):
        self.deadline = time.monotonic() + 15
        self.prefix = ''

    def get(self, path, params=None, maximum=2 * 1024 * 1024):
        # 调用方固定路径；没有浏览器可传入的主机、API 路径、命令或请求方法。
        if not re.fullmatch(r'(?:/v1\.\d{1,3})?/(?:version|containers/json|containers/[a-f0-9]{12,64}/logs)', path):
            raise DockerSourceError('Docker 日志请求无效。')
        timeout = min(5, self.deadline - time.monotonic())
        if timeout <= 0:
            raise DockerSourceError('Docker 日志读取超时，请减少所选服务后重试。')
        address = urlsplit(str(getattr(settings, 'OPS_DOCKER_URL', 'unix:///var/run/docker.sock')))
        if address.query or address.fragment or address.username or address.password:
            raise DockerSourceError('Docker 连接配置无效。')
        if address.scheme == 'unix' and address.path.startswith('/') and not address.netloc:
            connection = UnixConnection(address.path, timeout)
        elif address.scheme in ('http', 'https') and address.hostname and address.path in ('', '/'):
            factory = http.client.HTTPSConnection if address.scheme == 'https' else http.client.HTTPConnection
            connection = factory(address.hostname, address.port, timeout=timeout)
        else:
            raise DockerSourceError('请配置 Docker socket 或受控 Docker 日志代理地址。')
        try:
            connection.request('GET', path + ('?' + urlencode(params) if params else ''), headers={'Accept': '*/*'})
            response = connection.getresponse()
            if response.status != 200:
                raise DockerSourceError('Docker 无法提供容器日志，请检查容器是否仍存在、日志驱动及访问权限。')
            body = response.read(maximum + 1)
            return body[:maximum], len(body) > maximum
        except (OSError, http.client.HTTPException, AttributeError, ValueError):
            raise DockerSourceError('无法读取同机 Docker，请检查 Docker socket 挂载、组权限和服务状态。') from None
        finally:
            connection.close()

    def api_path(self, path):
        if not self.prefix:
            body, truncated = self.get('/version')
            try:
                version = json.loads(body)['ApiVersion']
                if truncated or not re.fullmatch(r'1\.\d{1,3}', version):
                    raise ValueError()
            except (ValueError, KeyError, TypeError):
                raise DockerSourceError('Docker 版本响应无效。') from None
            self.prefix = '/v' + version
        return self.prefix + path

    def containers(self):
        body, truncated = self.get(self.api_path('/containers/json'), {'all': 'true'})
        try:
            rows = json.loads(body)
            if truncated or not isinstance(rows, list):
                raise ValueError()
            result = []
            for row in rows:
                labels = row.get('Labels') or {}
                names = [name.lstrip('/') for name in row.get('Names', []) if isinstance(name, str)]
                identity = row.get('Id', '')
                if not IDENTIFIER.fullmatch(identity) or not names:
                    continue
                result.append({'id': identity, 'name': names[0], 'names': names,
                    'project': labels.get('com.docker.compose.project', ''),
                    'service': labels.get('com.docker.compose.service', ''),
                    'oneoff': str(labels.get('com.docker.compose.oneoff', '')).lower() == 'true',
                    'state': str(row.get('State', 'unknown'))[:30]})
            return result
        except (ValueError, TypeError, KeyError):
            raise DockerSourceError('Docker 容器列表无效或过大。') from None


def inventory():
    # 不返回容器环境变量、挂载、启动命令或任意 Docker 标签。
    return sorted(DockerClient().containers(), key=lambda row: (row['project'], row['service'], row['name']))


def selected_containers(source, containers):
    if source.get('project'):
        return [row for row in containers if row['project'] == source['project'] and not row['oneoff']
                and (not source.get('services') or row['service'] in source['services'])]
    return [row for row in containers if any(name in source.get('containers', []) for name in row['names'])]


def decode_stream(body, truncated):
    # 非 TTY 为 8 字节头的多路复用流；TTY 为原始文本。分别拼接两条流，兼容拆分帧。
    multiplexed = len(body) >= 8 and body[0] in (0, 1, 2) and body[1:4] == b'\0\0\0'
    if not multiplexed:
        return [('console', body)], truncated
    streams = {1: bytearray(), 2: bytearray()}
    offset = 0
    while offset < len(body):
        if offset + 8 > len(body):
            return [(name, bytes(streams[key])) for key, name in [(1, 'stdout'), (2, 'stderr')]], True
        kind, length = body[offset], struct.unpack('>I', body[offset + 4:offset + 8])[0]
        if kind not in (0, 1, 2) or body[offset + 1:offset + 4] != b'\0\0\0':
            raise DockerSourceError('Docker 日志流格式无效。')
        offset += 8
        if offset + length > len(body):
            truncated = True
            break
        if kind in streams:
            streams[kind].extend(body[offset:offset + length])
        offset += length
    return [(name, bytes(streams[key])) for key, name in [(1, 'stdout'), (2, 'stderr')]], truncated


def read_docker(source, values, start, end, limit=100, offset=0):
    client = DockerClient()
    containers = sorted(selected_containers(source, client.containers()), key=lambda row: row['id'])
    if not containers:
        raise DockerSourceError('未找到该来源的容器，请检查 Compose 项目或容器选择，并确认容器尚未删除。')
    if values.get('service'):
        containers = [row for row in containers if values['service'] == (row['service'] or row['name'])]
    truncated = len(containers) > MAX_CONTAINERS
    items, read_bytes, scanned = [], 0, 0
    for container in containers[:MAX_CONTAINERS]:
        if read_bytes >= MAX_BYTES or time.monotonic() >= client.deadline:
            truncated = True
            break
        params = {'stdout': 'true', 'stderr': 'true', 'timestamps': 'true', 'follow': 'false',
            'since': str(int(start.timestamp())), 'until': str(int(end.timestamp()) + 1), 'tail': str(TAIL)}
        body, cut = client.get(client.api_path('/containers/' + container['id'] + '/logs'), params,
                               maximum=min(4 * 1024 * 1024, MAX_BYTES - read_bytes))
        read_bytes += len(body)
        scanned += 1
        streams, cut = decode_stream(body, cut)
        truncated |= cut
        line_count = 0
        for stream_name, content in streams:
            text = content.decode('utf-8', errors='replace')
            if cut:
                text = text.rpartition('\n')[0]
            pending = None
            def append(record):
                nonlocal truncated
                stamp, message = record
                if len(message) > 65536:
                    truncated = True
                    return
                created = parse_datetime(stamp.group(1) + stamp.group(3))
                delta = created - datetime(1970, 1, 1, tzinfo=dt_timezone.utc)
                nanos = (delta.days * 86400 + delta.seconds) * 10**9 + int((stamp.group(2) or '').ljust(9, '0'))
                # 沿用文本/JSON 解析与脱敏，展示时间以 Docker 的记录时间为准。
                event = event_data(str(nanos), message, {'service_name': container['service'] or container['name']}, source)
                event.update(timestamp=str(nanos), created_at=datetime.fromtimestamp(nanos // 10**9, dt_timezone.utc)
                    .replace(microsecond=(nanos % 10**9) // 1000).isoformat(), timestamp_source='docker',
                    container=container['name'], container_id=container['id'][:12], stream=stream_name,
                    compose_project=container['project'])
                if start <= datetime.fromisoformat(event['created_at']) <= end and _matches(event, values):
                    items.append(event)
            for line in text.splitlines():
                match = STAMP.match(line)
                if match:
                    line_count += 1
                    if pending:
                        append(pending)
                    pending = (match, match.group(4))
                elif pending:
                    pending = (pending[0], pending[1] + '\n' + line)
            if pending:
                append(pending)
        truncated |= line_count >= TAIL
    items.sort(key=lambda item: int(item['timestamp']), reverse=True)
    return {'items': items[offset:offset + limit], 'has_more': len(items) > offset + limit,
            'matched_count': len(items), 'scan_truncated': bool(truncated),
            'scanned_containers': scanned, 'matched_containers': len(containers), 'read_bytes': read_bytes,
            'timestamp_note': '时间来自 Docker；只能查看容器日志驱动当前保留的记录。'}
