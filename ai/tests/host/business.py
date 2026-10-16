import json

from django.apps import apps
from django.db.models import Q
from django.utils import timezone

from ai.conf import integer
from ai.errors import AIError
from ai.files import extract_file
from ai.scenarios import scenario


MODEL_NAMES = {'track_project': 'TrackProject', 'contract': 'Contract',
               'track_project_progress_log': 'TrackProjectProgressLog',
               'attachment': 'AttachmentIndexTransaction'}


def permission_filter(user, Model, queryset):
    """复用原系统的数据、组织和项目权限过滤。"""
    return queryset if user.can_view or user.is_superuser else queryset.none()


def visible_queryset(user, tenant_id, object_type):
    """限定租户、删除状态和用户权限，取得可读取的业务记录集合。"""
    Model = apps.get_model('core', MODEL_NAMES[object_type])
    queryset = Model.objects.filter(tenant_id=tenant_id)
    fields = {field.name: field for field in Model._meta.fields}
    if 'is_delete' in fields:
        if fields['is_delete'].get_internal_type() == 'BooleanField':
            queryset = queryset.filter(is_delete=False)
        else:
            queryset = queryset.exclude(is_delete__in=['1', 'true', 'True'])
    queryset = permission_filter(user, Model, queryset)
    if object_type == 'track_project' and not user.is_superuser:
        queryset = queryset.filter(pk__in=user.get_access_track_projects())
    return queryset


def get_object(user, tenant_id, object_type, object_id):
    """只从授权记录集合中读取对象，统一处理不存在和越权情况。"""
    if object_type not in MODEL_NAMES:
        raise AIError('invalid_source', '不支持的业务对象。')
    obj = visible_queryset(user, tenant_id, object_type).filter(pk=object_id).first()
    if obj is None:
        raise AIError('source_unavailable', '资料不存在或当前用户无权访问。', 403)
    return obj


def source(record, object_type, fields):
    """按字段白名单整理资料正文，并保留可追踪的业务来源。"""
    values = {field: str(getattr(record, field, '') or '') for field in fields}
    return {'id': object_type + ':' + str(record.pk), 'object_type': object_type,
            'object_id': record.pk, 'location': 'record', 'name': str(getattr(record, 'name', '') or ''),
            'text': '\n'.join(field + ': ' + value for field, value in values.items())}


def check_sources(task, user):
    """重新验证来源权限及归属，防止记录或附件转移后继续访问旧结果。"""
    if task.source_type:
        get_object(user, task.tenant_id, task.source_type, task.source_id)
    for item in task.sources:
        if item.get('object_type') in MODEL_NAMES:
            record = get_object(user, task.tenant_id, item['object_type'], item['object_id'])
            if item['object_type'] == 'track_project_progress_log':
                if task.source_type != 'track_project' or record.track_project_id_id != task.source_id:
                    raise AIError('source_unavailable', '进展记录的业务归属已变更。', 403)
            if item['object_type'] == 'attachment':
                parent = apps.get_model('core', MODEL_NAMES[task.source_type]) if task.source_type else None
                if not parent or record.object_id != task.source_id or record.object_type != parent._meta.db_table:
                    raise AIError('source_unavailable', '附件的业务归属已变更。', 403)


def collect(user, tenant_id, data, uploads=()):
    """汇总本次所需的业务记录、文本和文件，超出范围或长度时明确拒绝。"""
    definition = scenario(data['scenario'])
    sources = []
    object_type, object_id = data.get('source_type', ''), data.get('source_id')
    if object_type:
        if object_type not in definition['object_types']:
            raise AIError('invalid_source', '该场景不支持此业务对象。')
        obj = get_object(user, tenant_id, object_type, object_id)
        if object_type == 'track_project':
            sources.append(source(obj, object_type, ('name', 'number', 'scope_content', 'notes')))
            logs = visible_queryset(user, tenant_id, 'track_project_progress_log').filter(track_project_id=obj.pk)
            if data.get('date_from'):
                logs = logs.filter(Q(application_date__date__gte=data['date_from']) |
                                   Q(application_date__isnull=True, create_time__date__gte=data['date_from']))
            if data.get('date_to'):
                logs = logs.filter(Q(application_date__date__lte=data['date_to']) |
                                   Q(application_date__isnull=True, create_time__date__lte=data['date_to']))
            maximum = integer('MAX_RECORDS', 100)
            selected = list(logs.order_by('create_time', 'pk')[:maximum + 1])
            if len(selected) > maximum:
                raise AIError('context_too_large', '记录数量超过限制，请缩小日期范围。')
            for log in selected:
                sources.append(source(log, 'track_project_progress_log',
                    ('application_date', 'notes', 'client_log', 'market_log', 'company_log', 'status_log')))
        else:
            # 合同只读取原文字段，不将银行账户等无关资料或计算字段发给模型。
            sources.append(source(obj, object_type, ('name', 'number', 'terms_content', 'content', 'breach_clause')))
    if data.get('text', '').strip():
        sources.append({'id': 'text:1', 'name': '提交的文本', 'location': 'text', 'text': data['text']})
    attachments = data.get('attachment_ids', [])
    if attachments and not object_type:
        raise AIError('invalid_source', '业务附件必须关联到本次分析的业务对象。')
    maximum = integer('MAX_FILES', 5)
    if len(uploads) + len(attachments) > maximum:
        raise AIError('too_many_files', '文件数量超过限制。')
    for attachment_id in attachments:
        attachment = get_object(user, tenant_id, 'attachment', attachment_id)
        Model = apps.get_model('core', MODEL_NAMES[object_type])
        if attachment.object_id != object_id or attachment.object_type != Model._meta.db_table:
            raise AIError('source_unavailable', '附件不属于当前业务对象。', 403)
        try:
            with attachment.file.open('rb') as file:
                raw = file.read(integer('MAX_FILE_BYTES', 10 * 1024 * 1024) + 1)
        except Exception:
            raise AIError('file_unavailable', '无法读取业务附件。') from None
        for segment in extract_file(attachment.file_name or attachment.file.name, raw):
            sources.append({'id': 'attachment:' + str(attachment_id) + ':' + segment['location'],
                            'object_type': 'attachment', 'object_id': attachment_id,
                            'name': attachment.file_name or '业务附件', **segment})
    for index, upload in enumerate(uploads, 1):
        raw = upload.read(integer('MAX_FILE_BYTES', 10 * 1024 * 1024) + 1)
        for segment in extract_file(upload.name, raw):
            sources.append({'id': 'upload:' + str(index) + ':' + segment['location'], 'name': upload.name, **segment})
    if not sources:
        raise AIError('empty_input', '请提供文本、文件或有权限的业务对象。')
    if len(json.dumps(sources, ensure_ascii=False)) > integer('MAX_CONTEXT_CHARS', 30000):
        raise AIError('context_too_large', '资料超过上下文限制，请缩小分析范围。')
    return {'sources': sources, 'read_at': timezone.now().isoformat()}


class FixtureBusinessBackend:
    """只用于回归测试的业务模型替身，生产配置不加载此模块。"""
    def collect_sources(self, user, tenant_id, data):
        return collect(user, tenant_id, data)['sources']

    def check_sources(self, task, user):
        check_sources(task, user)
