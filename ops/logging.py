"""多进程分别轮转 JSON 文件，并把安全结构索引到数据库供查询。"""
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
import socket
import threading
import traceback
import uuid
from django.apps import apps
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from .events import CONTEXT, uuid_value
from .flow import describe

GUARD = threading.local()
INTEGER_KEYS = {'configuration_id', 'duration_ms', 'input_tokens', 'output_tokens', 'source_count',
                'file_count', 'context_chars', 'http_status', 'content_chars', 'reasoning_chars', 'removed',
                'file_index', 'segment_count', 'recognized_count', 'review_count', 'retry_count'}
TOKEN_KEYS = {'scenario', 'stage', 'status', 'error_code', 'finish_reason', 'method', 'failed_step',
              'tool_name', 'tool_module', 'task_status'}
UUID_KEYS = {'attempt_id', 'conversation_id', 'agent_run_id', 'tool_call_id', 'draft_id', 'attachment_id', 'knowledge_base_id', 'document_id', 'version_id'}
SOURCES = {'web', 'worker', 'model', 'system', 'maintenance'}


def metadata_values(values):
    """普通元数据保持白名单，诊断正文走专用脱敏通道。"""
    result = {}
    for key, value in values.items():
        if key == 'exchange' and isinstance(value, dict):
            from .exchanges import capture_exchange
            sanitized = capture_exchange(**{name: value[name] for name in ('request', 'response', 'error') if name in value})
            sanitized['capture']['truncated'] |= bool(value.get('capture', {}).get('truncated'))
            result[key] = sanitized
        elif key in ('model', 'file_name') and isinstance(value, str):
            from .exchanges import clean_text
            result[key] = clean_text(value.replace('\\', '/').rsplit('/', 1)[-1] if key == 'file_name' else value)[:160]
        elif key in INTEGER_KEYS and type(value) is int and 0 <= value <= 10 ** 12:
            result[key] = value
        elif key in TOKEN_KEYS and isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9_.-]{1,64}', value):
            result[key] = value
        elif key in UUID_KEYS and uuid_value(value):
            result[key] = uuid_value(value)
        elif key == 'route' and isinstance(value, str) and re.fullmatch(r'[/a-zA-Z0-9_:<>.-]{1,200}', value):
            result[key] = value
    return result


def safe_stack(exc_info):
    """只保留异常类型与文件/函数/行号，不保留异常消息、源码或局部变量。"""
    if not exc_info or not exc_info[0]:
        return '', []
    base = Path(getattr(settings, 'BASE_DIR', Path(__file__).resolve().parent.parent)).resolve()
    frames = []
    for frame in traceback.extract_tb(exc_info[2])[-20:]:
        path = Path(frame.filename)
        try:
            filename = str(path.resolve().relative_to(base))
        except ValueError:
            filename = path.name
        frames.append({'file': filename[:200], 'function': frame.name[:80], 'line': frame.lineno})
    return exc_info[0].__name__[:80], frames


def payload_for(record):
    """同一条记录在文件与数据库使用相同 UUID；未知框架文本不原样保存。"""
    if hasattr(record, '_ops_payload'):
        return record._ops_payload
    # 自有模块可直接 logger.info/exception；第三方框架原文仍不自动采集。
    application = record.name == 'neopm' or record.name.startswith(('neopm.', 'ai.', 'ops.', 'accounts.')) or record.name in ('ai', 'ops', 'accounts')
    code = getattr(record, 'ops_event', 'application.log' if application else 'framework.event')
    if not isinstance(code, str) or not re.fullmatch(r'[a-zA-Z0-9_.-]{1,80}', code):
        code = 'application.log' if application else 'framework.event'
    context = getattr(record, 'ops_context', CONTEXT.get() if application else {})
    source = context.get('source', 'worker' if record.name.startswith('celery') else 'system')
    metadata = metadata_values(getattr(record, 'ops_metadata', {}))
    # 来源身份由部署设置赋予，不能由请求参数伪造。
    def identity(name, fallback):
        return re.sub(r'[^a-zA-Z0-9_.-]', '_', str(getattr(settings, name, fallback)))[:100] or fallback
    metadata.update(system=identity('OPS_SYSTEM_NAME', 'neopm-ai'),
        service=identity('OPS_SERVICE_NAME', 'ai-service'), environment=identity('OPS_ENVIRONMENT', 'local'),
        instance=identity('OPS_INSTANCE_ID', socket.gethostname()))
    from .exchanges import capture_exchange
    custom = application and (getattr(record, 'ops_message', False) or not hasattr(record, 'ops_event'))
    message = ''
    if custom:
        # 同一次脱敏处理消息和字段，避免密钥藏在普通消息或字段值里。
        fields = getattr(record, 'fields', {})
        fields = fields if isinstance(fields, dict) else {}
        safe = capture_exchange(error={'message': record.getMessage(), 'fields': fields,
            'context': getattr(record, 'ops_metadata', {})}).get('error', {})
        message = str(safe.get('message', '日志内容已截断'))[:240]
        if fields:
            metadata['fields'] = safe.get('fields', {})
    if application:
        try:
            filename = str(Path(record.pathname).resolve().relative_to(Path(settings.BASE_DIR).resolve()))
        except ValueError:
            filename = Path(record.pathname).name
        metadata.update(file=filename[:200], function=record.funcName[:80] if record.funcName else '', line=record.lineno)
    flow = describe(code, metadata)
    metadata.update({key: flow[key] for key in ('category', 'step', 'step_label')})
    exception_type, stack = getattr(record, 'ops_exception', None) or safe_stack(record.exc_info)
    if exception_type:
        metadata['exception_type'] = exception_type
    payload = {'id': str(uuid.uuid4()), 'created_at': timezone.now().isoformat(),
        'level': 'CRITICAL' if record.levelno >= 50 else 'ERROR' if record.levelno >= 40 else 'WARNING' if record.levelno >= 30 else 'INFO',
        'source': source if source in SOURCES else 'system', 'event_code': code, 'message': message or flow['description'] or (str(record.getMessage())[:240] if application else '框架运行事件'),
        'tenant_id': context.get('tenant_id') if type(context.get('tenant_id')) is int and context['tenant_id'] > 0 else None,
        'actor_id': context.get('actor_id') if type(context.get('actor_id')) is int and context['actor_id'] > 0 else None,
        'request_id': uuid_value(context.get('request_id')), 'task_id': uuid_value(context.get('task_id')),
        'error_code': metadata.get('error_code', ''), 'process_id': os.getpid(),
        'component': re.sub(r'[^a-zA-Z0-9_.-]', '', record.name)[:100], 'metadata': metadata, 'stack': stack}
    record._ops_payload = payload
    return payload


class SafeJsonFormatter(logging.Formatter):
    def format(self, record):
        payload = payload_for(record)
        # 顶层字段供 Alloy/Loki 等通用采集器解析，数据库仍复用原有元数据结构。
        identity = {key: payload['metadata'][key] for key in ('system', 'service', 'environment', 'instance', 'category', 'step', 'step_label')}
        return json.dumps({**payload, **identity, 'schema_version': 1}, ensure_ascii=False, separators=(',', ':'))


class ProcessFileHandler(RotatingFileHandler):
    """每个进程独立文件，避免 Windows / 多 worker 争用轮转文件。"""
    def __init__(self):
        directory = Path(settings.OPS_LOG_DIR)
        directory.mkdir(parents=True, exist_ok=True)
        super().__init__(directory / ('runtime-' + str(os.getpid()) + '.jsonl'),
                         maxBytes=settings.OPS_LOG_MAX_BYTES, backupCount=settings.OPS_LOG_BACKUPS,
                         encoding='utf-8', delay=True)
        self.process_id = os.getpid()

    def emit(self, record):
        # Linux prefork 子进程也必须切换到自己的文件。
        if self.process_id != os.getpid():
            if self.stream:
                self.stream.close()
                self.stream = None
            self.process_id = os.getpid()
            self.baseFilename = str(Path(settings.OPS_LOG_DIR).resolve() / ('runtime-' + str(self.process_id) + '.jsonl'))
        super().emit(record)

    def handleError(self, record):
        # 默认 logging 错误处理可能把原始日志参数打印出来。
        sys.stderr.write('Runtime log file sink unavailable.\n')


class DatabaseLogHandler(logging.Handler):
    """日志写入失败不影响业务请求，文件保留；禁止递归记录数据库异常。"""
    def emit(self, record):
        if getattr(GUARD, 'writing', False) or not apps.ready or not apps.is_installed('ops'):
            return
        GUARD.writing = True
        try:
            from .models import RuntimeLog
            payload = payload_for(record)
            searchable = ' '.join(str(payload[key] or '') for key in
                ('level', 'source', 'event_code', 'message', 'request_id', 'task_id', 'error_code', 'component'))
            searchable += ' ' + json.dumps(payload['metadata'], ensure_ascii=False)
            # 独立保存点隔离日志索引失败，不污染业务事务的回滚状态。
            with transaction.atomic():
                RuntimeLog.objects.create(**payload, search_text=searchable[:100000])
        except Exception:
            # 不记录连接异常原文，以免包含凭证；文件日志仍然存在。
            sys.stderr.write('Runtime log search index unavailable; check JSON log files.\n')
        finally:
            GUARD.writing = False
