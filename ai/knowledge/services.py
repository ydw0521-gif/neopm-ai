import base64
import hashlib
import json
import time
import uuid
from datetime import timedelta
from pathlib import PurePath

from django.contrib.auth import get_user_model
from django.db import OperationalError, connection, transaction
from django.db.models import F, Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from ai.conf import integer
from ai.errors import AIError
from ai.identity import tenant_for
from ai.security import decrypt, encrypt
from ai.services import invoke
from ops.events import emit, log_context
from .models import EmbeddingConfiguration, KnowledgeBase, KnowledgeDocument, KnowledgeVersion, KnowledgeChunk
from . import index
from .chunking import split_segments
from .configuration import normalize_config, config_fingerprint
from .markdown import parse_markdown
from . import access


def authorize(user, tenant_id, manage=False):
    user.refresh_from_db()
    for name in ('_perm_cache', '_user_perm_cache', '_group_perm_cache'):
        user.__dict__.pop(name, None)
    tenant_for(user, str(tenant_id))
    from ai.system_access import check_identity
    identity = check_identity(user, 'knowledge')
    if identity and manage:
        raise PermissionDenied('系统令牌不能管理知识库。')
    if manage and not (user.is_superuser or user.has_perm('ai.manage_knowledge')):
        raise PermissionDenied('需要知识库管理权限。')


def get_base(user, tenant_id, base_id, manage=True):
    authorize(user, tenant_id, manage)
    rows = KnowledgeBase.objects.filter(pk=base_id)
    base = (rows.filter(tenant_id=tenant_id) if manage else access.allowed_bases(user, tenant_id, rows)).first()
    if base is None:
        raise AIError('knowledge_unavailable', '知识库不存在或无权访问。', 404)
    if manage and base.is_shared and not access.is_platform_admin(user):
        raise PermissionDenied('共享知识库仅由平台管理员维护。')
    if not manage and not access.allowed_bases(user, tenant_id, KnowledgeBase.objects.filter(pk=base.pk)).exists():
        raise AIError('knowledge_unavailable', '知识库不存在或无权访问。', 404)
    return base


def get_document(user, tenant_id, document_id, read=True):
    authorize(user, tenant_id, True)
    document = KnowledgeDocument.objects.select_related('base').filter(
        pk=document_id, tenant_id=tenant_id, base__tenant_id=tenant_id, is_deleted=False).first()
    if document is None or (read and not access.allowed_documents(user, tenant_id,
            KnowledgeDocument.objects.filter(pk=document.pk)).exists()):
        raise AIError('knowledge_unavailable', '文档不存在或无权访问。', 404)
    if document.base.is_shared and not access.is_platform_admin(user):
        raise PermissionDenied('共享知识库仅由平台管理员维护。')
    return document


def version_data(item, body=False):
    result = {'id': str(item.pk), 'number': item.number, 'filename': item.filename,
        'status': item.status, 'stage': item.stage, 'chunk_count': item.chunk_count,
        'error_code': item.error_code, 'error_message': item.error_message, 'attempts': item.attempts,
        'embedding_id': item.embedding_id, 'chunking_config': normalize_config(item.chunking_config),
        'created_at': item.created_at.isoformat(),
        'published_at': item.published_at.isoformat() if item.published_at else None}
    if body:
        result['segments'] = json.loads(decrypt(item.encrypted_segments)) if item.encrypted_segments else []
        converted = bool(result['segments']) and all(s.get('format') == 'markdown' for s in result['segments'])
        result['content_format'] = 'markdown' if converted else 'plain_text'
        result['markdown'] = '\n\n'.join(s['text'] for s in result['segments']) if converted else None
        result['chunks'] = [{'id': str(row.pk), 'location': row.location, 'text': decrypt(row.encrypted_text)}
                            for row in item.chunks.order_by('sequence')]
    return result


def document_data(document):
    return {'id': str(document.pk), 'base_id': str(document.base_id), 'title': document.title,
        **access.policy_data(document),
        'is_enabled': document.is_enabled, 'published_version_id': str(document.published_version_id) if document.published_version_id else None,
        'versions': [version_data(item) for item in document.versions.order_by('-number')]}


def enqueue(version_id):
    from .tasks import ingest
    try:
        ingest.apply_async(args=[str(version_id)], queue='knowledge', retry=False, ignore_result=True)
    except Exception as error:
        KnowledgeVersion.objects.filter(pk=version_id, status='queued').update(status='failed', stage='queue',
            error_code='queue_unavailable', error_message='处理队列不可用，请恢复队列后重试。')
        emit('knowledge.ingest.failed', message='知识文档入队失败', level='ERROR', exc=error,
             version_id=str(version_id), error_code='queue_unavailable')


def add_version(user, tenant_id, base_id, title, filename, raw, document_id=None, policy=None):
    authorize(user, tenant_id, True)
    if not 0 < len(raw) <= 10 * 1024 * 1024:
        raise AIError('file_too_large', '文件不能为空或超过10 MiB。')
    filename = PurePath(filename.replace('\\', '/')).name[:200]
    if PurePath(filename).suffix.lower() not in ('.txt', '.md', '.pdf', '.docx'):
        raise AIError('unsupported_file', '知识库支持 TXT、Markdown、文字型 PDF、DOCX。')
    digest = hashlib.sha256(raw).hexdigest()
    with transaction.atomic():
        base = KnowledgeBase.objects.select_for_update().get(pk=get_base(user, tenant_id, base_id).pk)
        policy = policy or {}
        policy_roles = None
        if policy:
            target = KnowledgeDocument.objects.filter(pk=document_id, tenant_id=tenant_id, base=base).first() if document_id else None
            policy_roles = access.validate_policy(target or KnowledgeDocument(tenant_id=tenant_id), policy, tenant_id)
        chunking = normalize_config(base.chunking_config)
        fingerprint = config_fingerprint(chunking)
        if document_id:
            document = KnowledgeDocument.objects.select_for_update().filter(pk=document_id, base=base,
                tenant_id=tenant_id, is_deleted=False).first()
            if document is None:
                raise AIError('knowledge_unavailable', '文档不存在。', 404)
        else:
            # 内容相同但规则不同沿用文档建立新版本，避免重复建文档或误复用旧切片。
            candidates = KnowledgeVersion.objects.filter(tenant_id=tenant_id, document__base=base,
                document__is_deleted=False, digest=digest,
                document_id__in=access.allowed_documents(user, tenant_id,
                    KnowledgeDocument.objects.filter(tenant_id=tenant_id)).values('pk')
                ).select_related('document').order_by('-created_at')
            reusable = candidates.filter(chunking_fingerprint=fingerprint).first()
            if reusable and not policy:
                return reusable.document, reusable, False
            previous = candidates.first()
            document = previous.document if previous and not policy else KnowledgeDocument.objects.create(
                tenant_id=tenant_id, base=base, title=title, owner_id=user.pk)
        if policy:
            access.save_policy(document, policy.get('access_mode', document.access_mode), policy_roles, policy.get('organization_policy'))
        previous = document.versions.filter(digest=digest, chunking_fingerprint=fingerprint).first()
        if previous:
            return document, previous, False
        if KnowledgeVersion.objects.filter(tenant_id=tenant_id, document__is_deleted=False).count() >= integer('KNOWLEDGE_MAX_VERSIONS', 500):
            raise AIError('knowledge_capacity', '租户文档版本数量已达上限，请清理旧文档。', 409)
        latest = document.versions.order_by('-number').first()
        if base.embedding_id:
            # 与配置修改共用锁，避免首次引用和“尚未使用”检查并发，改变索引模型或维度。
            EmbeddingConfiguration.objects.select_for_update().get(pk=base.embedding_id, tenant_id=tenant_id)
        item = KnowledgeVersion.objects.create(tenant_id=tenant_id, document=document,
            number=latest.number+1 if latest else 1, owner_id=user.pk, filename=filename,
            digest=digest, chunking_config=chunking, chunking_fingerprint=fingerprint, encrypted_source=encrypt(base64.b64encode(raw).decode()), embedding=base.embedding)
        transaction.on_commit(lambda: enqueue(item.pk))
        emit('knowledge.ingest.queued', message='知识文档等待处理', document_id=str(document.pk),
             version_id=str(item.pk), knowledge_base_id=str(base.pk), status='queued')
    return document, item, True


def vectors_for(embedding, tenant_id, owner_id, texts):
    if embedding is None or embedding.tenant_id != tenant_id:
        raise AIError('embedding_required', '尚未配置 Embedding 模型，请在知识库设置中选择后重试。', 503)
    vectors = invoke(embedding.configuration_id, tenant_id, owner_id,
        {'input': texts, 'dimensions': embedding.dimensions}, purpose='knowledge_embedding', embeddings=True)
    return index.validate_vectors(vectors, len(texts), embedding.dimensions)


def process(version_id):
    started = time.monotonic()
    token = uuid.uuid4()
    with transaction.atomic():
        item = KnowledgeVersion.objects.select_for_update(of=('self',)).select_related('document__base', 'embedding__configuration').get(pk=version_id)
        if item.document.is_deleted or item.status != 'queued':
            return
        item.status, item.stage, item.run_id = 'running', 'parse', token
        item.deadline_at = timezone.now() + timedelta(minutes=30)
        item.attempts += 1
        item.save(update_fields=['status', 'stage', 'run_id', 'deadline_at', 'attempts', 'updated_at'])
    with log_context(tenant_id=item.tenant_id, actor_id=item.owner_id, task_id=None, source='worker',
            knowledge_base_id=str(item.document.base_id), document_id=str(item.document_id), version_id=str(item.pk)):
        fields = {'knowledge_base_id': str(item.document.base_id), 'document_id': str(item.document_id), 'version_id': str(item.pk)}
        emit('knowledge.ingest.started', message='开始处理知识文档', status='running', **fields)
        try:
            user = get_user_model().objects.get(pk=item.owner_id)
            authorize(user, item.tenant_id, True)
            raw = base64.b64decode(decrypt(item.encrypted_source))
            segments = parse_markdown(item.filename, raw)
            chunks = split_segments(segments, item.chunking_config)
            KnowledgeVersion.objects.filter(pk=item.pk, run_id=token, status='running').update(
                encrypted_segments=encrypt(json.dumps(segments, ensure_ascii=False)), stage='embedding')
            vectors = []
            batch_size = item.embedding.batch_size if item.embedding else 16
            for offset in range(0, len(chunks), batch_size):
                authorize(user, item.tenant_id, True)
                if not KnowledgeVersion.objects.filter(pk=item.pk, run_id=token, status='running',
                        document__is_deleted=False, deadline_at__gt=timezone.now()).exists():
                    raise AIError('knowledge_run_expired', '文档处理已过期或取消，请重试。', 409)
                vectors.extend(vectors_for(item.embedding, item.tenant_id, user.pk,
                    [row['text'] for row in chunks[offset:offset+batch_size]]))
            with transaction.atomic():
                # 删除与完成按文档锁串行，迟到结果不能复活已删除内容。
                document = KnowledgeDocument.objects.select_for_update().get(pk=item.document_id)
                current = KnowledgeVersion.objects.select_for_update().get(pk=item.pk)
                authorize(user, item.tenant_id, True)
                if document.is_deleted or current.run_id != token or current.status != 'running' or current.deadline_at <= timezone.now():
                    raise AIError('knowledge_run_expired', '文档处理已取消或过期。', 409)
                current.chunks.all().delete()
                for sequence, (chunk, vector) in enumerate(zip(chunks, vectors), 1):
                    row = KnowledgeChunk.objects.create(tenant_id=item.tenant_id, version=current, sequence=sequence,
                        location=chunk['location'], encrypted_text=encrypt(chunk['text']), embedding=vector)
                    index.store(row)
                current.status, current.stage, current.chunk_count = 'ready', 'finished', len(chunks)
                current.run_id = current.deadline_at = None
                current.finished_at = timezone.now()
                current.error_code = current.error_message = ''
                current.save()
            emit('knowledge.ingest.succeeded', message='知识文档处理完成，等待发布', status='ready',
                 segment_count=len(chunks), duration_ms=int((time.monotonic()-started)*1000), **fields)
        except Exception as error:
            database_busy = (connection.vendor == 'sqlite' and isinstance(error, OperationalError) and
                str(error).lower().startswith(('database is locked', 'database table is locked', 'database schema is locked')))
            code = error.code if isinstance(error, AIError) else 'knowledge_database_busy' if database_busy else 'knowledge_ingest_failed'
            message = (error.message if isinstance(error, AIError) else
                '数据库正忙，文档处理未完成；请稍后重试，已发生的向量调用可能计费。' if database_busy else
                '文档处理失败，请检查文件或配置后重试。')
            KnowledgeVersion.objects.filter(pk=item.pk, status='running', run_id=token).update(
                status='failed', stage='finished', error_code=code, error_message=message,
                run_id=None, deadline_at=None, finished_at=timezone.now())
            emit('knowledge.ingest.failed', message='知识文档处理失败', status='failed', level='ERROR',
                 error_code=code, exc=error, duration_ms=int((time.monotonic()-started)*1000), **fields)


def retry(user, tenant_id, version_id):
    authorize(user, tenant_id, True)
    with transaction.atomic():
        item = KnowledgeVersion.objects.select_for_update(of=('self',)).select_related('document__base').filter(
            pk=version_id, tenant_id=tenant_id, document__is_deleted=False).first()
        if item is None:
            raise AIError('knowledge_unavailable', '版本不存在。', 404)
        get_document(user, tenant_id, item.document_id)
        if item.status == 'ready' or item.status == 'running' and item.deadline_at and item.deadline_at > timezone.now():
            raise AIError('knowledge_busy', '版本已就绪或仍在处理中。', 409)
        if item.status == 'queued':
            return item
        if item.document.base.embedding_id:
            EmbeddingConfiguration.objects.select_for_update().get(pk=item.document.base.embedding_id, tenant_id=tenant_id)
        item.embedding = item.document.base.embedding
        item.status, item.stage = 'queued', 'queued'
        item.error_code = item.error_message = ''
        item.run_id = item.deadline_at = None
        item.save()
        transaction.on_commit(lambda: enqueue(item.pk))
        return item


def publish(user, tenant_id, version_id, expected_version_id):
    authorize(user, tenant_id, True)
    item = KnowledgeVersion.objects.filter(pk=version_id, tenant_id=tenant_id, document__is_deleted=False).first()
    if item is None:
        raise AIError('knowledge_unavailable', '版本不存在。', 404)
    get_document(user, tenant_id, item.document_id)
    with transaction.atomic():
        document = KnowledgeDocument.objects.select_for_update().select_related('base').get(pk=item.document_id)
        item = KnowledgeVersion.objects.select_for_update().get(pk=item.pk)
        actual = str(document.published_version_id) if document.published_version_id else None
        if document.is_deleted or not document.base.is_enabled or not document.is_enabled:
            raise AIError('knowledge_disabled', '请先启用知识库和文档。', 409)
        if actual != expected_version_id:
            raise AIError('knowledge_revision_conflict', '发布版本已变化，请刷新后重试。', 409)
        if item.status != 'ready' or not item.chunk_count or item.chunks.count() != item.chunk_count:
            raise AIError('knowledge_not_ready', '文档尚未完成向量化，不能发布。', 409)
        document.published_version = item
        document.save(update_fields=['published_version', 'updated_at'])
        item.published_at = timezone.now()
        item.save(update_fields=['published_at', 'updated_at'])
        emit('knowledge.published', message='知识文档版本已发布', document_id=str(document.pk), version_id=str(item.pk))
        return document


def visible(tenant_id, user):
    documents = access.allowed_documents(user, tenant_id, KnowledgeDocument.objects.all())
    return KnowledgeChunk.objects.select_related('version__document__base').filter(
        version__document_id__in=documents.values('pk'),
        tenant_id=F('version__tenant_id'), version__tenant_id=F('version__document__tenant_id'),
        version__document__tenant_id=F('version__document__base__tenant_id'), version__status='ready',
        version__document__base__is_enabled=True, version__document__is_enabled=True,
        version__document__is_deleted=False, version_id=F('version__document__published_version_id'))


def source(user, tenant_id, chunk_id):
    authorize(user, tenant_id)
    row = visible(tenant_id, user).filter(pk=chunk_id).first()
    if row is None:
        raise AIError('knowledge_source_unavailable', '资料已停用、更新或无权查看。', 404)
    return {'id': str(row.pk), 'title': row.version.document.title, 'knowledge_base': row.version.document.base.name,
        'document_id': str(row.version.document_id), 'version_id': str(row.version_id),
        'version': row.version.number, 'location': row.location, 'text': decrypt(row.encrypted_text)}


def search(user, tenant_id, query, base_id=None, retrieval=None):
    """检索已发布片段；retrieval 只供管理端检索测试临时试参数，模型和 Agent 路径不接收。"""
    authorize(user, tenant_id)
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 1000:
        raise AIError('invalid_query', '检索问题需为1–1000个字符。')
    query = query.strip()
    scoped = visible(tenant_id, user)
    if base_id:
        get_base(user, tenant_id, base_id, manage=False)
        scoped = scoped.filter(version__document__base_id=base_id)
    embedding_ids = list(scoped.values_list('version__embedding_id', flat=True).distinct())
    if len(embedding_ids) > 4:
        raise AIError('knowledge_capacity', '索引模型过多，请指定知识库检索。', 409)
    # 多库同时检索时各库用自己的阈值过滤自己的候选，合并后再按分数排序截断。
    base_ids = list(scoped.values_list('version__document__base_id', flat=True).distinct())
    bases = {}
    for base in KnowledgeBase.objects.filter(pk__in=base_ids):
        saved = {key: getattr(base, key) for key in index.RETRIEVAL_FIELDS}
        bases[str(base.pk)] = {**saved, **(retrieval or {})}
    top_k = max((params['top_k'] for params in bases.values()), default=index.DEFAULTS['top_k'])
    ranked = []
    from .models import EmbeddingConfiguration
    started = time.monotonic()
    emit('knowledge.search.started', message='开始知识检索', status='running')
    try:
        for embedding_id in embedding_ids:
            authorized = scoped.filter(version__embedding_id=embedding_id)
            if not authorized.exists():
                continue
            embedding = EmbeddingConfiguration.objects.select_related('configuration').get(pk=embedding_id)
            authorized = authorized.filter(version__tenant_id=embedding.tenant_id)
            if not authorized.exists():
                continue
            vector = vectors_for(embedding, embedding.tenant_id, user.pk, [query])[0]
            ranked.extend(index.ranked(authorized, vector, query, bases))
        hits = []
        for chunk, score in sorted(ranked, key=lambda item: item[1], reverse=True):
            try:
                data = source(user, tenant_id, chunk.pk)
            except AIError:
                continue
            data['score'] = round(score, 4)
            hits.append(data)
            if len(hits) >= top_k:
                break
        emit('knowledge.search.succeeded', message='知识检索完成', status='succeeded',
             recognized_count=len(hits), duration_ms=int((time.monotonic()-started)*1000),
             top_k=top_k, retrieval=bases)
        return hits
    except Exception as error:
        emit('knowledge.search.failed', message='知识检索失败', level='ERROR', exc=error,
             error_code=error.code if isinstance(error, AIError) else 'knowledge_search_failed')
        raise


def citation_sources(user, tenant_id, ids):
    result = []
    for chunk_id in ids[:6]:
        try:
            result.append({key: value for key, value in source(user, tenant_id, chunk_id).items() if key != 'text'})
        except AIError:
            result.append({'id': str(chunk_id), 'unavailable': True, 'title': '来源已更新或停用'})
    return result


def history_allowed(user, tenant_id, message):
    for chunk_id in message.get('knowledge_sources', []):
        try:
            source(user, tenant_id, chunk_id)
        except AIError:
            return False
    return True


def history_dependencies(messages):
    """兼容旧会话：旧回答未声明完整依赖，保守继承前文来源。"""
    result, inherited = [], []
    for original in messages:
        item = dict(original)
        if item.get('role') == 'assistant':
            own = item.get('knowledge_sources', [])
            inherited = list(own) if item.get('knowledge_dependency_version') == 1 else list(dict.fromkeys([*inherited, *own]))
            item['knowledge_sources'] = list(inherited)
        result.append(item)
    return result
