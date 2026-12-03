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
    'tenants': ('id', 'active'),
    'users': ('id', 'tenant_id', 'active'),
    'roles': ('id', 'tenant_id', 'name', 'active'),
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


def validate_mapping(value):
    if not isinstance(value, dict) or set(value) != set(FIELDS):
        raise ValidationError('必须配置 tenants、users、roles、user_roles 映射。')
    for kind, fields in FIELDS.items():
        entry = value[kind]
        if not isinstance(entry, dict) or set(entry) != {'table', *fields}:
            raise ValidationError('身份表映射字段不完整或包含不支持的字段。')
        identifier(entry['table'], table=True)
        for field in fields:
            identifier(entry[field])
    return value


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


@contextmanager
def directory(source):
    if not source.is_active:
        raise PermissionDenied('身份源已停用。')
    connection = None
    try:
        config = validate_connection(json.loads(decrypt(source.encrypted_connection)))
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


def select(cursor, source, kind, fields, conditions, active=False, limit=2001):
    entry = source.mapping[kind]
    clauses, params = [], []
    for key, value in conditions.items():
        clauses.append(sql.SQL('CAST({} AS text) = %s').format(identifier(entry[key])))
        params.append(str(value))
    if active:
        clauses.append(sql.SQL('{} = TRUE').format(identifier(entry['active'])))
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
        if len(select(cursor, source, 'tenants', ['id'], {'id': tenant_id}, active=True)) != 1:
            raise PermissionDenied('外部业务租户不可用。')
        if user_id is not None:
            users = select(cursor, source, 'users', ['id'], {'id': user_id, 'tenant_id': tenant_id}, active=True)
            if len(users) != 1:
                raise PermissionDenied('外部业务用户不可用。')
        if not include_roles:
            return []
        roles = select(cursor, source, 'roles', ['id', 'name'], {'tenant_id': tenant_id}, active=True)
        if user_id is not None:
            memberships = select(cursor, source, 'user_roles', ['role_id'],
                {'tenant_id': tenant_id, 'user_id': user_id})
            ids = {row[0] for row in memberships}
            roles = [row for row in roles if row[0] in ids]
        return [{'id': row[0], 'name': row[1]} for row in roles]


def external_context_unsaved(binding):
    return external_context(binding)


def binding_for(tenant_id):
    return IdentityTenantBinding.objects.select_related('source', 'tenant').filter(tenant_id=tenant_id).first()


def role_catalog(tenant_id):
    binding = binding_for(tenant_id)
    if binding:
        return external_context(binding, include_roles=True)
    return [{'id': str(role.pk), 'name': role.name}
            for role in LocalRole.objects.filter(tenant_id=tenant_id, is_active=True).order_by('name')]


def role_ids(user, tenant_id):
    binding = binding_for(tenant_id)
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
