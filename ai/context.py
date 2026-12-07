"""独立服务的资料入口：本地文本 / 文件，或显式配置的业务适配器。"""
import json
import time
from django.utils import timezone
from django.utils.module_loading import import_string
from .conf import integer, option
from .errors import AIError
from .files import extract_file
from .local_attachments import read_attachment
from .scenarios import scenario
from ops.events import emit


def business_backend():
    """仅加载受部署配置控制的适配器，客户端不能指定导入路径。"""
    return import_string(option('BUSINESS_BACKEND', 'ai.integrations.DisabledBusinessBackend'))()


def check_sources(task, user):
    """业务来源在执行与查询时复核；未配置适配器时拒绝访问旧来源。"""
    if task.source_type or any(item.get('object_type') for item in task.sources):
        business_backend().check_sources(task, user)


def collect(user, tenant_id, data, uploads=(), definition=None):
    """汇总授权资料并控制文件数量、来源格式和上下文大小。"""
    definition = definition or scenario(data['scenario'], tenant_id)
    sources = []
    object_type = data.get('source_type')
    attachments = data.get('attachment_ids', [])
    paths = data.get('attachment_paths', [])
    if len(uploads) + len(attachments) + len(paths) > integer('MAX_FILES', 5):
        raise AIError('too_many_files', '文件数量超过限制。')
    if attachments and not object_type:
        raise AIError('invalid_source', '业务附件必须关联到本次分析的业务对象。')
    if object_type:
        if object_type not in definition['object_types']:
            raise AIError('invalid_source', '该场景不支持此业务对象。')
        business_data = {key: value for key, value in data.items() if key not in ('text', 'idempotency_key', 'attachment_paths')}
        emit('input.business_started', tenant_id=tenant_id, actor_id=user.pk, scenario=data['scenario'])
        business_sources = list(business_backend().collect_sources(user, tenant_id, business_data))
        sources.extend(business_sources)
        emit('input.business_completed', tenant_id=tenant_id, actor_id=user.pk, scenario=data['scenario'], source_count=len(business_sources))
    if data.get('text', '').strip():
        sources.append({'id': 'text:1', 'name': '提交的文本', 'location': 'text', 'text': data['text']})
    for index, path in enumerate(paths, 1):
        name, raw = read_attachment(tenant_id, path)
        for segment in extract_file(name, raw):
            sources.append({'id': 'local:' + str(index) + ':' + segment['location'], 'name': name, **segment})
    for index, upload in enumerate(uploads, 1):
        fields = {'tenant_id': tenant_id, 'actor_id': user.pk, 'scenario': data['scenario'], 'file_name': upload.name, 'file_index': index}
        started = time.monotonic()
        emit('file.parse_started', **fields)
        try:
            raw = upload.read(integer('MAX_FILE_BYTES', 10 * 1024 * 1024) + 1)
            segments = extract_file(upload.name, raw)
        except Exception as error:
            emit('file.parse_failed', level='ERROR', error_code=error.code if isinstance(error, AIError) else 'internal_error',
                 exc=error, duration_ms=int((time.monotonic()-started)*1000), **fields)
            raise
        emit('file.parse_completed', duration_ms=int((time.monotonic()-started)*1000),
             segment_count=len(segments), context_chars=sum(len(segment['text']) for segment in segments), **fields)
        for segment in segments:
            sources.append({'id': 'upload:' + str(index) + ':' + segment['location'], 'name': upload.name, **segment})
    if not sources:
        raise AIError('empty_input', '请提供文本、文件或已接入的授权业务对象。')
    ids = set()
    for source in sources:
        if (not isinstance(source, dict) or not isinstance(source.get('id'), str)
                or not source['id'] or source['id'] in ids or not isinstance(source.get('text'), str)):
            raise AIError('invalid_source', '资料适配器返回了无效或重复的来源。')
        ids.add(source['id'])
    if len(json.dumps(sources, ensure_ascii=False)) > integer('MAX_CONTEXT_CHARS', 30000):
        raise AIError('context_too_large', '资料超过上下文限制，请缩小分析范围。')
    return {'sources': sources, 'read_at': timezone.now().isoformat()}
