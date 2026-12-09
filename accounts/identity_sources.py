"""身份目录适配层：外部目录只读，查询范围始终包含业务租户。"""
import json
import re
from contextlib import contextmanager

import psycopg2
from psycopg2 import sql
from rest_framework.exceptions import PermissionDenied, ValidationError

from ai.errors import AIError
from ai.security import decrypt
from .models import IdentityTenantBinding, LocalRole


FIELDS = {
    'tenants': ('id',),
    'users': ('id', 'tenant_id'),
    'roles': ('id', 'tenant_id', 'name'),
    'user_roles': ('user_id', 'role_id', 'tenant_id'),
}


def identifier(value, table=False):
    parts = value.split('.') if isinstance(value, str) else []
    if not parts or len(parts) > (2 if table else 1) or any(
            not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,62}', part) for part in parts):
        raise ValidationError('表名和字段名必须是有效标识符，表名可包含 schema。')
    return sql.Identifier(*parts)


def table_identifier(value):
    # 不依赖客户连接账号的 search_path。
    return identifier(value if '.' in value else 'public.' + value, table=True)


def mapping_fields(value):
    fields = dict(FIELDS)
    if not isinstance(value, dict):
        return fields
    if 'user_roles' not in value:
        fields.pop('user_roles')
        fields['users'] = (*fields['users'], 'role_id')
    if 'organizations' in value:
        fields['users'] = (*fields['users'], 'organization_id')
        org = value['organizations']
        fields['organizations'] = ('id', 'tenant_id', 'name')
        if isinstance(org, dict) and 'parent_id' in org:
            fields['organizations'] += ('parent_id',)
    if isinstance(value.get('tenants'), dict) and 'name' in value['tenants']:
        fields['tenants'] += ('name',)
    return fields


def validate_mapping(value):
    fields_by_kind = mapping_fields(value)
    if not isinstance(value, dict) or set(value) != set(fields_by_kind):
        raise ValidationError('请配置租户、用户、角色，并选择用户角色外键或用户角色关系表。')
    normalized = {}
    for kind, fields in fields_by_kind.items():
        entry = value[kind]
        required = {'table', *fields}
        legacy = {'active'} if kind != 'user_roles' else set()
        if not isinstance(entry, dict) or not required <= set(entry) or set(entry) - required - legacy:
            raise ValidationError('身份表映射字段不完整或包含不支持的字段。')
        identifier(entry['table'], table=True)
        for field in fields:
            identifier(entry[field])
        # Old saved mappings may contain active; external status is no longer queried.
        normalized[kind] = {key: entry[key] for key in ('table', *fields)}
    return normalized


def validate_connection(value):
    required = {'host', 'port', 'dbname', 'user', 'password'}
    if not isinstance(value, dict) or not required <= set(value) or set(value) - required - {'sslmode'}:
        raise ValidationError('连接需要 host、port、dbname、user、password，可选 sslmode。')
    if any(not isinstance(value[key], str) or not value[key] or len(value[key]) > 2048
           for key in ('host', 'dbname', 'user', 'password')):
        raise ValidationError('连接字段不能为空或超过长度限制。')
    if type(value['port']) is not int or not 1 <= value['port'] <= 65535:
        raise ValidationError('数据库端口无效。')
    if value.get('sslmode', 'require') not in ('require', 'verify-ca', 'verify-full'):
        raise ValidationError('外部身份连接需要 TLS。')
    return {**value, 'sslmode': value.get('sslmode', 'require')}


def connection_config(source):
    config = validate_connection(json.loads(decrypt(source.encrypted_connection)))
    if getattr(source, 'data_source_id', None):
        from ai.insights.models import DataSource
        data_source = DataSource.objects.filter(pk=source.data_source_id,
            tenant_id=source.owner_tenant_id, is_enabled=True).first()
        if data_source is None:
            raise AIError('identity_source_unavailable', '关联数据源不存在或已停用，请检查数据源配置。', 503)
        target = {'host': data_source.host, 'port': data_source.port,
            'dbname': data_source.database, 'user': data_source.username,
            'sslmode': data_source.sslmode if data_source.sslmode in ('verify-ca', 'verify-full') else 'require'}
        if any(config[key] != value for key, value in target.items()):
            raise AIError('identity_source_changed', '数据源连接目标已变更，请在身份与权限中重新验证并保存配置。', 503)
        config['password'] = decrypt(data_source.encrypted_password)
    return config


@contextmanager
def directory(source):
    if not source.is_active or getattr(source, 'is_deleted', False):
        raise PermissionDenied('身份源已停用。')
    connection = None
    try:
        config = connection_config(source)
        validate_mapping(source.mapping)
        connection = psycopg2.connect(**config, connect_timeout=5,
            options='-c statement_timeout=5000 -c lock_timeout=1000 -c idle_in_transaction_session_timeout=10000 -c default_transaction_read_only=on')
        connection.set_session(readonly=True)
        with connection.cursor() as cursor:
            cursor.execute('SET LOCAL search_path TO pg_catalog')
            yield cursor
    except psycopg2.Error:
        # 不能向调用者回显主机、SQL、数据库账号或驱动异常。
        raise AIError('identity_source_unavailable', '身份源暂时不可用，请稍后重试。', 503) from None
    finally:
        if connection is not None:
            connection.close()


def select(cursor, source, kind, fields, conditions, limit=2001):
    entry = source.mapping[kind]
    clauses, params = [], []
    for key, value in conditions.items():
        clauses.append(sql.SQL('CAST({} AS text) = %s').format(identifier(entry[key])))
        params.append(str(value))
    query = sql.SQL('SELECT {} FROM {} WHERE {} LIMIT %s').format(
        sql.SQL(', ').join(sql.SQL('CAST({} AS text)').format(identifier(entry[key])) for key in fields),
        table_identifier(entry['table']), sql.SQL(' AND ').join(clauses))
    cursor.execute(query, [*params, limit])
    rows = cursor.fetchall()
    if len(rows) >= limit:
        raise AIError('identity_directory_capacity', '身份目录结果过多，请缩小范围。', 503)
    return rows


def external_context(binding, user_id=None, include_roles=False):
    if binding.pk:
        binding.refresh_from_db()
    source = binding.source
    if not binding.is_active or not binding.tenant.is_active:
        raise PermissionDenied('业务租户映射已停用。')
    tenant_id = binding.external_tenant_id
    with directory(source) as cursor:
        if len(select(cursor, source, 'tenants', ['id'], {'id': tenant_id})) != 1:
            raise PermissionDenied('外部业务租户不可用。')
        if user_id is not None:
            user_fields = ['id', 'role_id'] if include_roles and 'user_roles' not in source.mapping else ['id']
            users = select(cursor, source, 'users', user_fields, {'id': user_id, 'tenant_id': tenant_id})
            if len(users) != 1:
                raise PermissionDenied('外部业务用户不可用。')
        if not include_roles:
            return []
        roles = select(cursor, source, 'roles', ['id', 'name'], {'tenant_id': tenant_id})
        if user_id is not None:
            if 'user_roles' in source.mapping:
                memberships = select(cursor, source, 'user_roles', ['role_id'],
                    {'tenant_id': tenant_id, 'user_id': user_id})
                ids = {row[0] for row in memberships}
            else:
                ids = {users[0][1]} - {None}
            roles = [row for row in roles if row[0] in ids]
        return [{'id': row[0], 'name': row[1]} for row in roles]


def external_context_unsaved(binding):
    return external_context(binding)


def validate_configuration(binding):
    """Validate scope and every selected column without loading the directory."""
    try:
        external_context_unsaved(binding)
    except PermissionDenied:
        raise AIError('identity_scope_invalid', '原系统身份范围不可用，请核对范围编号和启用状态。') from None
    source = binding.source
    with directory(source) as cursor:
        for kind, fields in mapping_fields(source.mapping).items():
            entry = source.mapping[kind]
            scope_field = 'id' if kind == 'tenants' else 'tenant_id'
            query = sql.SQL('SELECT {} FROM {} WHERE CAST({} AS text) = %s LIMIT 1').format(
                sql.SQL(', ').join(identifier(entry[field]) for field in fields),
                table_identifier(entry['table']), identifier(entry[scope_field]))
            cursor.execute(query, [binding.external_tenant_id])


def tenant_catalog(source):
    """Read the original system's tenants; no users or role data cross this boundary."""
    fields = ['id', 'name'] if 'name' in source.mapping['tenants'] else ['id']
    entry = source.mapping['tenants']
    with directory(source) as cursor:
        cursor.execute(sql.SQL('SELECT {} FROM {} LIMIT 2001').format(
            sql.SQL(', ').join(sql.SQL('CAST({} AS text)').format(identifier(entry[field])) for field in fields),
            table_identifier(entry['table'])))
        rows = cursor.fetchall()
    ids = [row[0] for row in rows]
    if len(rows) >= 2001:
        raise AIError('identity_directory_capacity', '租户数量超过当前同步上限，请联系管理员。', 503)
    if len(ids) != len(set(ids)) or any(not value or len(value) > 128 or value.strip() != value
            or any(ord(char) < 32 for char in value) for value in ids):
        raise AIError('identity_directory_invalid', '原系统租户编号为空、重复或格式无效。', 503)
    return [{'id': row[0], 'name': (row[1] or row[0]) if len(row) > 1 else row[0]} for row in rows]


def validate_source(source):
    with directory(source) as cursor:
        for kind, fields in mapping_fields(source.mapping).items():
            entry = source.mapping[kind]
            cursor.execute(sql.SQL('SELECT {} FROM {} LIMIT 0').format(
                sql.SQL(', ').join(identifier(entry[field]) for field in fields), table_identifier(entry['table'])))
    return tenant_catalog(source)


def binding_for(tenant_id):
    return IdentityTenantBinding.objects.select_related('source', 'tenant').filter(tenant_id=tenant_id).first()


def role_catalog(tenant_id):
    binding = binding_for(tenant_id)
    if binding and getattr(binding.source, 'is_deleted', False):
        return []
    if binding:
        return external_context(binding, include_roles=True)
    return [{'id': str(role.pk), 'name': role.name}
            for role in LocalRole.objects.filter(tenant_id=tenant_id, is_active=True).order_by('name')]


def role_ids(user, tenant_id):
    binding = binding_for(tenant_id)
    if binding and getattr(binding.source, 'is_deleted', False):
        return set()
    if binding:
        from .system_auth import identity_for
        identity = identity_for(user)
        if not identity or identity.tenant_binding_id != binding.pk:
            # 平台管理员不自动获得客户业务角色。
            return set()
        return {row['id'] for row in external_context(binding, identity.external_id, include_roles=True)}
    return {str(pk) for pk in LocalRole.objects.filter(tenant_id=tenant_id, is_active=True,
        members__pk=user.pk, members__tenant_id=tenant_id, members__is_active=True).values_list('pk', flat=True)}


def source_key(tenant_id):
    binding = binding_for(tenant_id)
    return str(binding.source_id) if binding else 'local'


def organization_catalog(tenant_id):
    binding = binding_for(tenant_id)
    if not binding or getattr(binding.source, 'is_deleted', False) or 'organizations' not in binding.source.mapping:
        return []
    external_context(binding)
    source = binding.source
    fields = ['id', 'name']
    if 'parent_id' in source.mapping['organizations']:
        fields.append('parent_id')
    with directory(source) as cursor:
        rows = select(cursor, source, 'organizations', fields, {'tenant_id': binding.external_tenant_id})
    ids = [row[0] for row in rows]
    if len(ids) != len(set(ids)):
        raise AIError('identity_directory_invalid', '组织编号不唯一，请检查身份映射。', 503)
    parents = {row[0]: row[2] if len(row) > 2 else None for row in rows}
    for current in parents:
        seen = set()
        while current in parents:
            if current in seen:
                raise AIError('identity_directory_invalid', '组织层级存在循环，请检查身份映射。', 503)
            seen.add(current)
            current = parents[current]
    return [{'id': row[0], 'name': row[1], 'parent_id': row[2] if len(row) > 2 else None} for row in rows]


def organization_ids(user, tenant_id):
    binding = binding_for(tenant_id)
    if not binding or getattr(binding.source, 'is_deleted', False) or 'organizations' not in binding.source.mapping:
        return set()
    from .system_auth import identity_for
    identity = identity_for(user)
    if not identity or identity.tenant_binding_id != binding.pk:
        return set()
    external_context(binding, identity.external_id)
    with directory(binding.source) as cursor:
        rows = select(cursor, binding.source, 'users', ['organization_id'],
                      {'id': identity.external_id, 'tenant_id': binding.external_tenant_id})
    if len(rows) != 1:
        raise PermissionDenied('外部业务用户不可用。')
    return {rows[0][0]} - {None}
