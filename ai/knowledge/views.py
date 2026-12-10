import base64

from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import HttpResponse
from rest_framework import serializers

from ai.errors import AIError
from ai.models import ModelConfiguration
from ai.security import decrypt
from ai.serializers import ConfigurationSerializer
from ai.views import AIView, response
from . import index, services
from .configuration import normalize_config
from . import access
from .models import EmbeddingConfiguration, KnowledgeBase, KnowledgeDocument, KnowledgeVersion


class Strict(serializers.Serializer):
    def to_internal_value(self, data):
        if not hasattr(data, 'keys') or set(data.keys()) - set(self.fields):
            raise serializers.ValidationError({'non_field_errors': ['请求包含不支持的字段。']})
        return super().to_internal_value(data)


class RetrievalInput(serializers.Serializer):
    """检索参数；保存配置与检索测试共用同一套取值范围，避免两处漂移。"""
    top_k = serializers.IntegerField(min_value=1, max_value=20, required=False)
    semantic_threshold = serializers.FloatField(min_value=0, max_value=1, required=False)
    lexical_threshold = serializers.FloatField(min_value=0, max_value=1, required=False)
    semantic_weight = serializers.FloatField(min_value=0, max_value=1, required=False)


class BaseInput(RetrievalInput, Strict):
    name = serializers.CharField(max_length=100)
    description = serializers.CharField(max_length=1000, allow_blank=True, required=False)
    is_enabled = serializers.BooleanField(required=False)
    is_shared = serializers.BooleanField(required=False)
    embedding_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    chunking_config = serializers.JSONField(required=False)
    access_mode = serializers.ChoiceField(choices=['all', 'restricted'], required=False)
    organization_policy = serializers.JSONField(required=False)
    allowed_role_ids = serializers.ListField(child=serializers.CharField(max_length=128), max_length=2000, required=False)

    def validate_chunking_config(self, value):
        return normalize_config(value)


class ChunkingPreviewInput(Strict):
    text = serializers.CharField(max_length=100000, trim_whitespace=False)
    chunking_config = serializers.JSONField(required=False)

    def validate_chunking_config(self, value):
        return normalize_config(value)


class RebuildInput(Strict):
    source_version_id = serializers.UUIDField()


class DocumentInput(Strict):
    title = serializers.CharField(max_length=200)
    text = serializers.CharField(max_length=100000, required=False)
    file = serializers.FileField(required=False)
    access_mode = serializers.ChoiceField(choices=['inherit', 'restricted'], required=False)
    organization_policy = serializers.JSONField(required=False)
    allowed_role_ids = serializers.ListField(child=serializers.CharField(max_length=128), max_length=2000, required=False)

    def validate(self, attrs):
        if ('text' in attrs) == ('file' in attrs):
            raise serializers.ValidationError('请上传一个文件或填写正文。')
        return attrs


class PublishInput(Strict):
    expected_version_id = serializers.UUIDField(allow_null=True)


class ToggleInput(Strict):
    is_enabled = serializers.BooleanField(required=False)
    access_mode = serializers.ChoiceField(choices=['inherit', 'restricted'], required=False)
    organization_policy = serializers.JSONField(required=False)
    allowed_role_ids = serializers.ListField(child=serializers.CharField(max_length=128), max_length=2000, required=False)


class SearchInput(RetrievalInput, Strict):
    query = serializers.CharField(max_length=1000)
    base_id = serializers.UUIDField(required=False)


class EmbeddingInput(Strict):
    name = serializers.CharField(max_length=100)
    base_url = serializers.URLField(max_length=500)
    model = serializers.CharField(max_length=120)
    api_key = serializers.CharField(max_length=2048, required=False, write_only=True)
    clear_api_key = serializers.BooleanField(required=False)
    dimensions = serializers.IntegerField(min_value=1, max_value=4096)
    batch_size = serializers.IntegerField(min_value=1, max_value=32, required=False)
    call_limit = serializers.IntegerField(min_value=0, max_value=10000000, required=False)
    max_concurrency = serializers.IntegerField(min_value=1, max_value=20, required=False)
    connect_timeout = serializers.IntegerField(min_value=1, max_value=60, required=False)
    response_timeout = serializers.IntegerField(min_value=1, max_value=300, required=False)
    is_enabled = serializers.BooleanField(required=False)


class EmbeddingModelSerializer(ConfigurationSerializer):
    protocol = serializers.ChoiceField(choices=['embeddings'])


def checked(serializer, data, **kwargs):
    item = serializer(data=data, **kwargs)
    item.is_valid(raise_exception=True)
    return item.validated_data


def base_data(base, user):
    documents = base.documents.filter(is_deleted=False)
    return {'id': str(base.pk), 'name': base.name, 'description': base.description,
        **access.policy_data(base),
        'is_enabled': base.is_enabled, 'is_shared': base.is_shared, 'embedding_id': base.embedding_id,
        'chunking_config': normalize_config(base.chunking_config),
        **{key: getattr(base, key) for key in index.RETRIEVAL_FIELDS},
        'document_count': documents.count(),
        'published_count': documents.filter(is_enabled=True, published_version__isnull=False).count()}


def embedding_data(item):
    config = item.configuration
    return {'id': item.pk, 'configuration_id': config.pk, 'dimensions': item.dimensions, 'batch_size': item.batch_size,
        **{name: getattr(config, name) for name in ('name', 'base_url', 'model', 'is_enabled', 'call_limit',
            'calls_used', 'max_concurrency', 'connect_timeout', 'response_timeout')}, 'has_api_key': bool(config.encrypted_api_key)}


class ManageView(AIView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        services.authorize(request.user, self.tenant_id, True)


class TenantsView(ManageView):
    def get(self, request):
        from accounts.models import IdentitySource, Tenant
        from accounts import identity_sources as directory
        from ops.permissions import can_switch_tenant
        sources = IdentitySource.objects.filter(is_deleted=False, is_active=True)
        if not can_switch_tenant(request.user):
            sources = sources.filter(bindings__tenant_id=self.tenant_id, bindings__is_active=True)
        source = sources.order_by('-multi_tenant', 'created_at').first()
        items = []
        if source is not None:
            bindings = source.bindings.filter(is_active=True, tenant__is_active=True)
            if not can_switch_tenant(request.user):
                bindings = bindings.filter(tenant_id=self.tenant_id)
            mapped = dict(bindings.values_list('external_tenant_id', 'tenant_id'))
            items = [{'id': mapped[row['id']], 'external_tenant_id': row['id'], 'name': row['name']}
                     for row in directory.tenant_catalog(source) if row['id'] in mapped]
        # Older knowledge retains its original partition, including partitions
        # that have no binding in the new directory. Never reassign customer data.
        platform_id = source.owner_tenant_id if source else request.user.tenant_id
        existing = Q(pk__in=KnowledgeBase.objects.values('tenant_id'))
        if access.is_platform_admin(request.user):
            existing |= Q(pk=platform_id)
        historical = Tenant.objects.filter(existing, is_active=True).exclude(
            pk__in=[row['id'] for row in items]).order_by('pk')
        if not can_switch_tenant(request.user):
            historical = historical.filter(pk=self.tenant_id)
        items.extend({'id': row.pk, 'external_tenant_id': None,
                      'name': '平台知识库' if access.is_platform_admin(request.user) and row.pk == platform_id else row.name,
                      'is_platform': bool(access.is_platform_admin(request.user) and row.pk == platform_id)}
                     for row in historical)
        return response(items)


class ChunkingPreviewView(ManageView):
    def post(self, request):
        values = checked(ChunkingPreviewInput, request.data)
        config = normalize_config(values.get('chunking_config'))
        stats = {}
        chunks = services.split_segments([{'location': 'text', 'text': values['text']}], config, stats=stats)
        warnings = []
        if config['mode'] in ('delimiter', 'regex') and not stats['boundary_count']:
            warnings.append('没有匹配到分隔符，当前仅按长度切分；请检查分隔符与原文是否一致。')
        return response({'chunk_count': len(chunks), 'chunks': chunks[:50], 'truncated': len(chunks) > 50,
                         'boundary_count': stats['boundary_count'], 'warnings': warnings})


class DocumentRebuildView(ManageView):
    def post(self, request, document_id):
        values = checked(RebuildInput, request.data)
        document = services.get_document(request.user, self.tenant_id, document_id)
        source = document.versions.filter(pk=values['source_version_id'], tenant_id=self.tenant_id).first()
        if source is None or not source.encrypted_source:
            raise AIError('knowledge_unavailable', '源文件不存在或已删除。', 404)
        document, version, created = services.add_version(request.user, self.tenant_id, document.base_id,
            document.title, source.filename, base64.b64decode(decrypt(source.encrypted_source)), document.pk)
        return response({'document': services.document_data(document), 'version': services.version_data(version),
                         'reused': not created}, 201 if created else 200)


class OptionsView(AIView):
    def get(self, request):
        services.authorize(request.user, self.tenant_id)
        return response({'can_manage': request.user.is_superuser or request.user.has_perm('ai.manage_knowledge'),
            'can_share': access.is_platform_admin(request.user),
            'identity_source': access.source_key(self.tenant_id),
            'notice': '知识资料按业务租户和文档授权检索；聊天附件不会自动入库。'})


class RolesView(ManageView):
    def get(self, request):
        return response({'identity_source': access.source_key(self.tenant_id),
                         'roles': access.role_catalog(self.tenant_id), 'organizations': access.organization_catalog(self.tenant_id)})


class EmbeddingsView(ManageView):
    def get(self, request):
        return response([embedding_data(item) for item in EmbeddingConfiguration.objects.select_related('configuration').filter(tenant_id=self.tenant_id)])

    def post(self, request):
        values = checked(EmbeddingInput, request.data)
        dimensions, batch = values.pop('dimensions'), values.pop('batch_size', 16)
        serializer = EmbeddingModelSerializer(data={**values, 'protocol': 'embeddings'}, context={'tenant_id': self.tenant_id})
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                config = serializer.save(tenant_id=self.tenant_id)
                item = EmbeddingConfiguration.objects.create(tenant_id=self.tenant_id, configuration=config,
                    dimensions=dimensions, batch_size=batch)
        except IntegrityError:
            raise AIError('configuration_conflict', '配置名称已存在。', 409) from None
        return response(embedding_data(item), 201)


class EmbeddingView(ManageView):
    def patch(self, request, embedding_id):
        values = checked(EmbeddingInput, request.data, partial=True)
        with transaction.atomic():
            item = EmbeddingConfiguration.objects.select_for_update().select_related('configuration').filter(
                pk=embedding_id, tenant_id=self.tenant_id).first()
            if item is None:
                raise AIError('configuration_unavailable', '配置不存在。', 404)
            config = ModelConfiguration.objects.select_for_update().get(pk=item.configuration_id)
            if KnowledgeVersion.objects.filter(embedding=item).exists() and (
                any(key in values and values[key] != getattr(config, key) for key in ('model', 'base_url')) or
                values.get('dimensions', item.dimensions) != item.dimensions):
                raise AIError('embedding_immutable', '该模型已用于文档版本；变更模型、地址或维度请创建新配置并重建版本。', 409)
            item.dimensions = values.pop('dimensions', item.dimensions)
            item.batch_size = values.pop('batch_size', item.batch_size)
            serializer = EmbeddingModelSerializer(config, data=values, partial=True, context={'tenant_id': self.tenant_id})
            serializer.is_valid(raise_exception=True)
            try:
                serializer.save()
                item.save()
            except IntegrityError:
                raise AIError('configuration_conflict', '配置名称已存在。', 409) from None
            item.configuration = config
            return response(embedding_data(item))


class EmbeddingTestView(ManageView):
    def post(self, request, embedding_id):
        checked(Strict, request.data)
        item = EmbeddingConfiguration.objects.select_related('configuration').filter(pk=embedding_id, tenant_id=self.tenant_id).first()
        if item is None:
            raise AIError('configuration_unavailable', '配置不存在。', 404)
        services.vectors_for(item, self.tenant_id, request.user.pk, ['知识库连接测试'])
        return response({'connected': True, 'dimensions': item.dimensions})


class BasesView(ManageView):
    def get(self, request):
        # This endpoint manages configuration; reading content remains separately authorized.
        rows = KnowledgeBase.objects.filter(tenant_id=self.tenant_id)
        return response([base_data(item, request.user) for item in rows.order_by('-created_at')])

    def post(self, request):
        values = checked(BaseInput, request.data)
        validate_sharing(request.user, KnowledgeBase(tenant_id=self.tenant_id), values)
        validate_embedding(values, self.tenant_id)
        roles = access.validate_policy(KnowledgeBase(tenant_id=self.tenant_id), values, self.tenant_id)
        values.pop('allowed_role_ids', None)
        try:
            with transaction.atomic():
                item = KnowledgeBase.objects.create(tenant_id=self.tenant_id, owner_id=request.user.pk, **values)
                access.save_policy(item, item.access_mode, roles, values.get('organization_policy'))
        except IntegrityError:
            raise AIError('knowledge_conflict', '知识库名称已存在。', 409) from None
        return response(base_data(item, request.user), 201)


def validate_embedding(values, tenant_id):
    if values.get('embedding_id') and not EmbeddingConfiguration.objects.filter(pk=values['embedding_id'], tenant_id=tenant_id).exists():
        raise AIError('configuration_unavailable', 'Embedding 配置不存在或不属于当前租户。')


def validate_sharing(user, base, values):
    if ('is_shared' in values or base.is_shared) and not access.is_platform_admin(user):
        from rest_framework.exceptions import PermissionDenied
        raise PermissionDenied('仅平台管理员可以配置共享知识库。')
    if values.get('is_shared', base.is_shared):
        policy = values.get('organization_policy', base.organization_policy)
        if values.get('access_mode', base.access_mode) != 'all' or policy.get('mode', 'all') != 'all':
            raise AIError('invalid_shared_policy', '共享知识库须面向全部组织，不能按某个租户的角色或组织授权。')


class BaseView(ManageView):
    def patch(self, request, base_id):
        values = checked(BaseInput, request.data, partial=True)
        validate_embedding(values, self.tenant_id)
        base = services.get_base(request.user, self.tenant_id, base_id)
        try:
            with transaction.atomic():
                base = KnowledgeBase.objects.select_for_update().get(pk=base.pk)
                validate_sharing(request.user, base, values)
                roles = access.validate_policy(base, values, self.tenant_id)
                values.pop('allowed_role_ids', None)
                for key, value in values.items():
                    setattr(base, key, value)
                base.save()
                access.save_policy(base, base.access_mode, roles, values.get('organization_policy'))
        except IntegrityError:
            raise AIError('knowledge_conflict', '知识库名称已存在。', 409) from None
        return response(base_data(base, request.user))


class DocumentsView(ManageView):
    def get(self, request, base_id):
        base = services.get_base(request.user, self.tenant_id, base_id)
        try:
            page = max(1, int(request.query_params.get('page', 1)))
        except ValueError:
            raise AIError('invalid_page', '页码无效。') from None
        rows = base.documents.filter(is_deleted=False).order_by('-updated_at')
        query = request.query_params.get('q', '')[:200]
        if query:
            rows = rows.filter(title__icontains=query)
        items = list(rows[(page-1)*20:page*20])
        readable = set(access.allowed_documents(request.user, self.tenant_id,
            base.documents.filter(pk__in=[item.pk for item in items])).values_list('pk', flat=True))
        return response({'items': [{**services.document_data(item), 'can_read': item.pk in readable} for item in items],
            'total': rows.count(), 'page': page, 'page_size': 20})

    def post(self, request, base_id):
        return upload(self, request, base_id)


def upload(view, request, base_id, document_id=None):
    values = checked(DocumentInput, request.data)
    file = values.get('file')
    if file is not None and file.size > 10 * 1024 * 1024:
        raise AIError('file_too_large', '文件超过10 MiB。')
    raw = file.read(10 * 1024 * 1024 + 1) if file is not None else values['text'].encode('utf-8')
    document, version, created = services.add_version(request.user, view.tenant_id, base_id,
        values['title'], file.name if file is not None else 'document.txt', raw, document_id,
        policy={key: values[key] for key in ('access_mode', 'allowed_role_ids', 'organization_policy') if key in values})
    return response({'document': services.document_data(document), 'version': services.version_data(version), 'reused': not created}, 201 if created else 200)


class DocumentView(ManageView):
    def get(self, request, document_id):
        return response(services.document_data(services.get_document(request.user, self.tenant_id, document_id)))

    def patch(self, request, document_id):
        values = checked(ToggleInput, request.data)
        item = services.get_document(request.user, self.tenant_id, document_id, read=False)
        with transaction.atomic():
            item = KnowledgeDocument.objects.select_for_update().get(pk=item.pk)
            roles = access.validate_policy(item, values, self.tenant_id)
            if 'is_enabled' in values:
                item.is_enabled = values['is_enabled']
                item.save(update_fields=['is_enabled', 'updated_at'])
            access.save_policy(item, values.get('access_mode', item.access_mode), roles, values.get('organization_policy'))
        return response({'id': str(item.pk), 'is_enabled': item.is_enabled, **access.policy_data(item)})

    def delete(self, request, document_id):
        item = services.get_document(request.user, self.tenant_id, document_id)
        with transaction.atomic():
            item = KnowledgeDocument.objects.select_for_update().get(pk=item.pk)
            item.is_deleted, item.is_enabled, item.published_version = True, False, None
            item.save()
            item.versions.update(status='deleted', run_id=None, deadline_at=None, encrypted_source='', encrypted_segments='')
            # 首版规模有界，立即事务清理；pgvector 外键级联，不依赖外部异步清理成功。
            for version in item.versions.all():
                version.chunks.all().delete()
        return response({'deleted': True})


class VersionsView(ManageView):
    def post(self, request, document_id):
        document = services.get_document(request.user, self.tenant_id, document_id)
        return upload(self, request, document.base_id, document.pk)


class VersionView(ManageView):
    def get(self, request, version_id):
        item = KnowledgeVersion.objects.filter(pk=version_id, tenant_id=self.tenant_id, document__is_deleted=False).first()
        if item is None:
            raise AIError('knowledge_unavailable', '版本不存在。', 404)
        services.get_document(request.user, self.tenant_id, item.document_id)
        return response(services.version_data(item, body=True))


class VersionStatusView(ManageView):
    def get(self, request, version_id):
        # Uploaders can track their own job even when content permissions exclude them.
        rows = KnowledgeVersion.objects.filter(pk=version_id, tenant_id=self.tenant_id,
            document__tenant_id=self.tenant_id,
            document__base__tenant_id=self.tenant_id, document__is_deleted=False)
        if not access.is_platform_admin(request.user):
            rows = rows.filter(owner_id=request.user.pk)
        item = rows.first()
        if item is None:
            raise AIError('knowledge_unavailable', '上传任务不存在或无权访问。', 404)
        return response({'id': str(item.pk), **{key: getattr(item, key) for key in
            ('status', 'stage', 'error_code', 'error_message')}})


class RetryView(ManageView):
    def post(self, request, version_id):
        checked(Strict, request.data)
        return response(services.version_data(services.retry(request.user, self.tenant_id, version_id)))


class PublishView(ManageView):
    def post(self, request, version_id):
        values = checked(PublishInput, request.data)
        expected = str(values['expected_version_id']) if values['expected_version_id'] else None
        return response(services.document_data(services.publish(request.user, self.tenant_id, version_id, expected)))


class SearchView(ManageView):
    """管理员检索测试；检索参数只覆盖本次调用，不写回知识库配置。"""
    def post(self, request):
        values = checked(SearchInput, request.data)
        retrieval = {key: values.pop(key) for key in list(values) if key in index.RETRIEVAL_FIELDS}
        return response({'sources': services.search(request.user, self.tenant_id, retrieval=retrieval, **values)})


class SourceView(AIView):
    def get(self, request, chunk_id):
        result = response(services.source(request.user, self.tenant_id, chunk_id))
        result['Cache-Control'] = 'private, no-store'
        return result


class DownloadView(AIView):
    def get(self, request, chunk_id):
        import base64
        source = services.source(request.user, self.tenant_id, chunk_id)
        item = KnowledgeVersion.objects.get(pk=source['version_id'])
        result = HttpResponse(base64.b64decode(decrypt(item.encrypted_source)), content_type='application/octet-stream')
        result['Content-Disposition'] = 'attachment; filename="knowledge-document' + ('.' + item.filename.rsplit('.', 1)[-1] if '.' in item.filename else '.txt') + '"'
        result['Cache-Control'] = 'private, no-store'
        return result


class QueryView(AIView):
    """供业务系统检索已发布知识；不能覆盖管理员检索参数。"""
    def post(self, request):
        class Query(Strict):
            query = serializers.CharField(max_length=1000)
            base_id = serializers.UUIDField(required=False)
        values = checked(Query, request.data)
        return response({'sources': services.search(request.user, self.tenant_id, **values)})
