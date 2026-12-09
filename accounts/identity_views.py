"""身份源、业务租户映射和本地角色的管理 API。"""
import json
from copy import copy

from django.db import IntegrityError, transaction
from django.db.models import Q
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, NotFound, ValidationError

from ai.security import decrypt, encrypt
from ai.errors import AIError
from ai.strict_serializers import StrictSerializer
from ai.views import AIView, response
from . import identity_sources as directory
from . import identity_lifecycle as lifecycle
from . import identity_tenants
from .models import IdentitySource, IdentityTenantBinding, IntegrationClient, LocalRole, Tenant, User


class SourceInput(StrictSerializer):
    name = serializers.CharField(max_length=100)
    external_tenant_id = serializers.CharField(max_length=128, required=False, write_only=True)
    confirm_reset = serializers.BooleanField(required=False, write_only=True)
    source_revision = serializers.CharField(max_length=64, required=False, write_only=True)
    connection = serializers.JSONField(write_only=True, required=False)
    data_source_id = serializers.IntegerField(min_value=1, required=False, write_only=True)
    data_source_revision = serializers.IntegerField(min_value=1, required=False, write_only=True)
    mapping = serializers.JSONField()
    is_active = serializers.BooleanField(required=False)
    multi_tenant = serializers.BooleanField(required=False)
    password = serializers.CharField(max_length=2048, trim_whitespace=False, write_only=True, required=False)

    def validate(self, attrs):
        if attrs.get('multi_tenant') and 'external_tenant_id' in attrs:
            raise ValidationError('多租户身份目录不配置固定租户编号。')
        if 'data_source_id' in attrs:
            if 'connection' in attrs or 'password' in attrs:
                raise ValidationError('选择数据源时无需提交连接或密码。')
            if 'data_source_revision' not in attrs or 'mapping' not in attrs:
                raise ValidationError('请选择数据源的表和字段。')
        elif 'data_source_revision' in attrs:
            raise ValidationError('请同时选择数据源。')
        elif not self.partial and 'connection' not in attrs:
            raise ValidationError('请选择数据源。')
        if 'password' in attrs and (not self.partial or 'connection' in attrs):
            raise ValidationError('单独轮换密码仅用于修改现有身份源，不能同时提交连接配置。')
        return attrs

    def validate_connection(self, value):
        return directory.validate_connection(value)

    def validate_mapping(self, value):
        return directory.validate_mapping(value)


class BindingInput(StrictSerializer):
    external_tenant_id = serializers.CharField(max_length=128)


class RoleInput(StrictSerializer):
    name = serializers.CharField(max_length=100)
    is_active = serializers.BooleanField(required=False)
    member_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, max_length=2000)


def checked(cls, data, **kwargs):
    form = cls(data=data, **kwargs)
    form.is_valid(raise_exception=True)
    return form.validated_data


def source_data(item):
    return {'id': str(item.pk), 'name': item.name, 'is_active': item.is_active,
            'multi_tenant': item.multi_tenant,
            'data_source_id': item.data_source_id, 'source_revision': lifecycle.revision(item), 'usage': lifecycle.usage(item),
            'mapping': directory.validate_mapping(item.mapping), 'has_connection': bool(item.encrypted_connection),
            'bindings': [{'id': row.pk, 'external_tenant_id': row.external_tenant_id,
                          'tenant_id': row.tenant_id, 'tenant_name': row.tenant.name,
                          'is_current_space': row.tenant_id == item.owner_tenant_id,
                          'is_active': row.is_active} for row in item.bindings.all()]}


class DirectoryManageView(AIView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if getattr(request.user, 'is_integration_identity', False) or not (
                request.user.is_superuser or request.user.has_perm('accounts.manage_integrations')):
            raise PermissionDenied('需要接入系统管理权限。')


class IdentityDataSourcesView(DirectoryManageView):
    def get(self, request):
        from ai.insights.models import DataSource
        owner_id = self.tenant_id
        if request.user.is_superuser:
            configured = IdentitySource.objects.filter(is_deleted=False).filter(
                Q(multi_tenant=True) | Q(owner_tenant_id=self.tenant_id)).order_by('-multi_tenant', 'created_at').first()
            if configured:
                owner_id = configured.owner_tenant_id
        return response([{'id': row.pk, 'name': row.name, 'schema': row.schema,
                          'revision': row.revision,
                          'tables': [table for table in row.metadata if table.get('enabled', True)]}
                         for row in DataSource.objects.filter(tenant_id=owner_id, is_enabled=True).order_by('id')])


def resolve_data_source(values, tenant_id):
    if 'data_source_id' not in values:
        return values
    from ai.insights.models import DataSource
    source = DataSource.objects.filter(pk=values['data_source_id'], tenant_id=tenant_id, is_enabled=True).first()
    if source is None:
        raise NotFound('数据源不存在或已停用。')
    if values.pop('data_source_revision') != source.revision:
        raise ValidationError('数据源已更新，请重新选择表和字段。')
    tables = {f'{source.schema}.{table["name"]}': table for table in source.metadata if table.get('enabled', True)}
    for kind, fields in directory.mapping_fields(values['mapping']).items():
        entry = values['mapping'][kind]
        table = tables.get(entry['table'])
        if table is None:
            raise ValidationError('所选表不在数据源已同步并启用的表中。')
        columns = {column['name'] for column in table['columns']}
        if any(entry[field] not in columns for field in fields):
            raise ValidationError('所选字段不在数据源表中，请重新选择。')
    # Keep a connection snapshot: later data-source edits must not silently change identity authority.
    values['connection'] = directory.validate_connection({
        'host': source.host, 'port': source.port, 'dbname': source.database,
        'user': source.username, 'password': decrypt(source.encrypted_password),
        'sslmode': source.sslmode if source.sslmode in ('verify-ca', 'verify-full') else 'require',
    })
    return values


def validate_and_apply(source, tenant, external_tenant_id):
    current = IdentityTenantBinding.objects.select_for_update().filter(tenant=tenant).first()
    if current and current.source_id != source.pk and not current.source.is_deleted:
        raise AIError('identity_scope_locked', '已生效的身份范围不能直接更换，请先迁移用户身份和授权。')
    if source.bindings.filter(external_tenant_id=external_tenant_id).exclude(tenant=tenant).exists():
        raise AIError('identity_legacy_binding', '该身份范围仍被旧空间占用，请先迁移旧空间的身份和授权。')
    # A fresh object ensures validation uses the candidate configuration, not a DB refresh.
    candidate = IdentityTenantBinding(source=source, tenant=tenant, external_tenant_id=external_tenant_id)
    if not source.is_active:
        candidate.source = copy(source)
        candidate.source.is_active = True
    directory.validate_configuration(candidate)
    candidate.source = source
    if current:
        current.source = source
        current.external_tenant_id = external_tenant_id
        current.is_active = True
        current.save(update_fields=['source', 'external_tenant_id', 'is_active'])
    else:
        candidate.save()


def validate_multi_tenant(source):
    candidate = copy(source)
    candidate.is_active = True
    catalog = directory.validate_source(candidate)
    identity_tenants.sync_tenants(source, catalog)


def managed_sources(user, tenant_id):
    rows = IdentitySource.objects.filter(is_deleted=False)
    return rows.filter(Q(owner_tenant_id=tenant_id) | Q(multi_tenant=True)) if user.is_superuser else rows.filter(owner_tenant_id=tenant_id)


class SourcesView(DirectoryManageView):
    def get(self, request):
        return response([source_data(row) for row in managed_sources(request.user, self.tenant_id)])

    def post(self, request):
        values = resolve_data_source(checked(SourceInput, request.data), self.tenant_id)
        connection = values.pop('connection')
        external_tenant_id = values.pop('external_tenant_id', None)
        values.setdefault('multi_tenant', external_tenant_id is None)
        if not values['multi_tenant'] and external_tenant_id is None:
            raise ValidationError('请选择多租户身份目录模式。')
        values.pop('confirm_reset', None)
        values.pop('source_revision', None)
        with transaction.atomic():
            tenant = Tenant.objects.select_for_update().get(pk=self.tenant_id)
            if managed_sources(request.user, self.tenant_id).exists() or IdentitySource.objects.filter(is_deleted=False, multi_tenant=True).exists():
                raise ValidationError('当前系统已配置身份来源，请修改现有配置。')
            try:
                item = IdentitySource.objects.create(owner_tenant_id=self.tenant_id,
                    encrypted_connection=encrypt(json.dumps(connection)), **values)
            except IntegrityError:
                raise AIError('identity_source_exists', '原系统身份目录已配置，请刷新后编辑现有配置。', 409) from None
            if item.multi_tenant:
                validate_multi_tenant(item)
            else:
                validate_and_apply(item, tenant, external_tenant_id)
        return response(source_data(item), 201)


class SourceView(DirectoryManageView):
    def get(self, request, source_id):
        return response(source_data(self.get_source(source_id)))

    def get_source(self, source_id, lock=False):
        rows = managed_sources(self.request.user, self.tenant_id).filter(pk=source_id)
        item = (rows.select_for_update() if lock else rows).first()
        if item is None:
            raise NotFound('身份源不存在。')
        return item

    def patch(self, request, source_id):
        existing = self.get_source(source_id)
        values = resolve_data_source(checked(SourceInput, request.data, partial=True), existing.owner_tenant_id)
        external_tenant_id = values.pop('external_tenant_id', None)
        confirmed = values.pop('confirm_reset', False)
        expected_revision = values.pop('source_revision', None)
        validate_configuration = external_tenant_id is not None or 'mapping' in values or 'multi_tenant' in values
        with transaction.atomic():
            tenant = Tenant.objects.select_for_update().get(pk=existing.owner_tenant_id)
            item = self.get_source(source_id, lock=True)
            if item.multi_tenant and (values.get('multi_tenant') is False or external_tenant_id is not None):
                raise ValidationError('多租户身份目录不能改为固定租户范围。')
            if 'password' in values and item.data_source_id:
                raise ValidationError('连接密码请在关联数据源中修改。')
            validate_configuration = validate_configuration or ('connection' in values and (
                item.multi_tenant or item.bindings.filter(tenant=tenant).exists()))
            actual_revision = lifecycle.revision(item)
            if expected_revision is not None and expected_revision != actual_revision:
                raise AIError('identity_source_changed', '配置已被其他操作修改，请重新打开配置后再试。', 409)
            previous_mapping = directory.validate_mapping(item.mapping)
            updated_mapping = {key: dict(entry) for key, entry in values.get('mapping', previous_mapping).items()}
            # Display labels do not change which tenant an identity belongs to.
            previous_mapping['tenants'].pop('name', None)
            updated_mapping['tenants'].pop('name', None)
            # Adding organizations for the first time does not reinterpret existing grants.
            if 'organizations' not in previous_mapping and 'organizations' in updated_mapping:
                updated_mapping = {key: dict(value) for key, value in updated_mapping.items() if key != 'organizations'}
                updated_mapping['users'].pop('organization_id', None)
            changed = updated_mapping != previous_mapping
            if 'connection' in values:
                previous = json.loads(decrypt(item.encrypted_connection))
                changed = changed or any(values['connection'].get(key) != previous.get(key)
                    for key in ('host', 'port', 'dbname', 'user', 'sslmode'))
            changed = changed or (external_tenant_id is not None and item.bindings.filter(tenant=tenant).exclude(external_tenant_id=external_tenant_id).exists())
            reset_required = changed and (item.bindings.exists() or IntegrationClient.objects.filter(identity_source=item).exists())
            if reset_required and (not confirmed or expected_revision is None):
                counts = lifecycle.usage(item)
                raise AIError('identity_reset_required', f"此修改将清除 {counts['bases']} 个知识库、{counts['documents']} 份文档的原角色或组织授权，使 {counts['identities']} 个旧外部身份和 {counts['clients']} 个接口凭证的现有令牌失效。知识库和文档保留，授权需重新选择。确认修改？", 409)
            if 'connection' in values:
                item.encrypted_connection = encrypt(json.dumps(values.pop('connection')))
            if 'password' in values:
                connection = json.loads(decrypt(item.encrypted_connection))
                connection['password'] = values.pop('password')
                item.encrypted_connection = encrypt(json.dumps(connection))
            for key, value in values.items():
                setattr(item, key, value)
            try:
                item.save()
            except IntegrityError:
                raise AIError('identity_source_exists', '已有统一身份目录，请使用现有配置。', 409) from None
            if validate_configuration:
                if item.multi_tenant:
                    validate_multi_tenant(item)
                else:
                    current = directory.binding_for(tenant.pk)
                    scope = external_tenant_id or (current.external_tenant_id if current and current.source_id == item.pk else None)
                    if scope is None:
                        raise AIError('identity_scope_required', '请使用多租户模式验证并保存配置。')
                    validate_and_apply(item, tenant, scope)
            if reset_required:
                lifecycle.reset_access(item)
        return response(source_data(item))

    def delete(self, request, source_id):
        class DeleteInput(StrictSerializer):
            source_revision = serializers.CharField(max_length=64)
            confirm_reset = serializers.BooleanField()
        values = checked(DeleteInput, request.data)
        existing = self.get_source(source_id)
        with transaction.atomic():
            Tenant.objects.select_for_update().get(pk=existing.owner_tenant_id)
            item = self.get_source(source_id, lock=True)
            if not values['confirm_reset']:
                raise AIError('identity_reset_required', '请确认删除身份配置及清除原授权。', 409)
            if values['source_revision'] != lifecycle.revision(item):
                raise AIError('identity_source_changed', '配置已变更，请刷新后重新确认删除。', 409)
            lifecycle.reset_access(item, deleting=True)
            item.bindings.update(is_active=False)
            # Retain the inactive reference for old credentials; it cannot become local access.
            item.is_deleted, item.is_active, item.encrypted_connection = True, False, ''
            item.save(update_fields=['is_deleted', 'is_active', 'encrypted_connection'])
        return response({'deleted': True})


class SyncTenantsView(SourceView):
    http_method_names = ['post', 'options']

    def post(self, request, source_id):
        checked(StrictSerializer, request.data)
        existing = self.get_source(source_id)
        with transaction.atomic():
            Tenant.objects.select_for_update().get(pk=existing.owner_tenant_id)
            source = self.get_source(source_id, lock=True)
            if not source.multi_tenant:
                raise ValidationError('请先编辑配置并验证保存，升级为多租户身份目录。')
            validate_multi_tenant(source)
        return response(source_data(source))


class BindingsView(SourceView):
    http_method_names = ['post', 'options']

    def post(self, request, source_id):
        values = checked(BindingInput, request.data)
        with transaction.atomic():
            tenant = Tenant.objects.select_for_update().get(pk=self.tenant_id)
            source = self.get_source(source_id, lock=True)
            if source.multi_tenant:
                raise ValidationError('多租户目录自动识别原系统租户，无需手动绑定当前系统。')
            if IdentityTenantBinding.objects.filter(tenant=tenant).exists():
                raise AIError('identity_already_bound', '当前系统已绑定身份目录，不能重复绑定。')
            if source.bindings.filter(external_tenant_id=values['external_tenant_id']).exists():
                raise AIError('identity_legacy_binding', '该身份范围仍被旧空间的绑定占用，停用不会释放绑定；请先清理或迁移旧绑定后再试。')
            # 外部目录为当前系统提供身份，不另建数据空间。
            binding = IdentityTenantBinding(source=source, tenant=tenant, **values)
            directory.external_context_unsaved(binding)
            binding.save()
        return response({'id': binding.pk, 'tenant_id': tenant.pk,
                         'external_tenant_id': binding.external_tenant_id}, 201)


class BindingView(SourceView):
    http_method_names = ['patch', 'options']

    def patch(self, request, source_id, binding_id):
        class Toggle(StrictSerializer):
            is_active = serializers.BooleanField()
        values = checked(Toggle, request.data)
        with transaction.atomic():
            source = self.get_source(source_id, lock=True)
            binding = source.bindings.select_for_update().filter(pk=binding_id).first()
            if binding is None:
                raise NotFound('租户映射不存在。')
            binding.is_active = values['is_active']
            binding.save(update_fields=['is_active'])
        return response({'id': binding.pk, 'is_active': binding.is_active})


class RolesView(DirectoryManageView):
    def get(self, request):
        roles = directory.role_catalog(self.tenant_id)
        if not directory.binding_for(self.tenant_id):
            roles = [{'id': str(row.pk), 'name': row.name, 'is_active': row.is_active,
                      'member_ids': list(row.members.values_list('pk', flat=True))}
                     for row in LocalRole.objects.filter(tenant_id=self.tenant_id)]
        return response({'source': directory.source_key(self.tenant_id), 'roles': roles})

    def post(self, request):
        return self.save_role(request)

    def save_role(self, request, role_id=None):
        if directory.binding_for(self.tenant_id):
            raise ValidationError('外部角色只能在原系统维护。')
        values = checked(RoleInput, request.data, partial=role_id is not None)
        members = values.pop('member_ids', None)
        with transaction.atomic():
            if role_id is None:
                item = LocalRole(tenant_id=self.tenant_id)
            else:
                item = LocalRole.objects.select_for_update().filter(pk=role_id, tenant_id=self.tenant_id).first()
                if item is None:
                    raise NotFound('角色不存在。')
            if members is not None and User.objects.filter(pk__in=set(members), tenant_id=self.tenant_id,
                    is_integration_identity=False).count() != len(set(members)):
                raise ValidationError('成员必须是当前数据空间的本地用户。')
            if 'name' in values and LocalRole.objects.filter(tenant_id=self.tenant_id,
                    name=values['name']).exclude(pk=item.pk).exists():
                raise ValidationError('角色名称已存在。')
            for key, value in values.items():
                setattr(item, key, value)
            item.save()
            if members is not None:
                item.members.set(members)
        return response({'id': str(item.pk), 'name': item.name, 'is_active': item.is_active}, 201 if role_id is None else 200)


class RoleView(RolesView):
    http_method_names = ['patch', 'options']

    def patch(self, request, role_id):
        return self.save_role(request, role_id)

    def post(self, request, role_id):
        from rest_framework.exceptions import MethodNotAllowed
        raise MethodNotAllowed('POST')


class MembersView(DirectoryManageView):
    def get(self, request):
        if directory.binding_for(self.tenant_id):
            raise ValidationError('外部用户及角色成员应在原系统维护。')
        query = request.query_params.get('q', '').strip()[:100]
        rows = User.objects.filter(tenant_id=self.tenant_id, is_integration_identity=False).order_by('username', 'pk')
        if query:
            condition = Q(username__icontains=query) | Q(first_name__icontains=query) | Q(last_name__icontains=query)
            if query.isdecimal() and len(query) < 19:
                condition |= Q(pk=int(query))
            rows = rows.filter(condition)
        items = list(rows[:101])
        return response({'items': [{'id': row.pk, 'username': row.username,
            'name': row.get_full_name() or row.username, 'is_active': row.is_active and not row.is_locked}
            for row in items[:100]], 'has_more': len(items) > 100})
