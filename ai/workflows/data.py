"""复用已启用数据源，只读、参数化查询已选表；不使用模型生成的 SQL。"""
from psycopg2 import sql
from rest_framework.exceptions import ValidationError

from ai.errors import AIError
from ai.insights import database
from ai.models import BusinessConnection
from .schema import IDENTIFIER, reference_config


def connection_for(tenant_id, connection_id):
    item = BusinessConnection.objects.select_related('data_source').filter(
        pk=connection_id, tenant_id=tenant_id, is_enabled=True, data_source__is_enabled=True).first()
    if item is None:
        raise AIError('business_connection_unavailable', '业务连接不存在、已停用或无权访问。', 404)
    return item


def external_tenant(tenant_id, source):
    from accounts.models import IdentityTenantBinding
    binding = IdentityTenantBinding.objects.select_related('source').filter(tenant_id=tenant_id, is_active=True).first()
    if binding is None or not binding.source.is_active or binding.source.is_deleted or binding.source.data_source_id != source.pk:
        raise AIError('business_tenant_unmapped', '请先将当前业务租户的身份目录绑定到此数据源。', 409)
    if binding.source.owner_tenant_id != source.tenant_id:
        raise AIError('business_tenant_unmapped', '身份目录与数据源归属不一致。', 409)
    return binding.external_tenant_id


def catalog_table(source, table, columns):
    if any(not isinstance(v, str) or not IDENTIFIER.fullmatch(v) for v in [source.schema, table, *columns]):
        raise ValidationError('表名或字段名无效。')
    meta = next((t for t in source.metadata if t['name'] == table and t.get('enabled', True)), None)
    if meta is None or set(columns) - {c['name'] for c in meta.get('columns', [])}:
        raise AIError('business_metadata_missing', f'请在数据源同步并启用 {table} 表及所需字段。', 409)
    return meta


def rows(source, table, columns, tenant_id, *, filters=None, tenant_column='tenant_id', global_column=None, limit=501,
         all_tenants=False):
    filters = filters or {}
    catalog_table(source, table, [*columns, tenant_column, *filters, *([global_column] if global_column else [])])
    # 跨租户读取仅供平台管理员导入表单配置，运行时资料查询仍使用默认租户过滤。
    conditions = [] if all_tenants else [sql.SQL('CAST({} AS text) = %s').format(sql.Identifier(tenant_column))]
    params = [] if all_tenants else [str(tenant_id)]
    if global_column and not all_tenants:
        conditions[0] = sql.SQL('({} OR {} = TRUE)').format(conditions[0], sql.Identifier(global_column))
    for key, value in filters.items():
        conditions.append(sql.SQL('{} = %s').format(sql.Identifier(key)))
        params.append(value)
    query = sql.SQL('SELECT {} FROM {}.{} WHERE {} ORDER BY {} LIMIT %s').format(
        sql.SQL(', ').join(map(sql.Identifier, columns)), sql.Identifier(source.schema), sql.Identifier(table),
        sql.SQL(' AND ').join(conditions) if conditions else sql.SQL('TRUE'), sql.Identifier(columns[0]))
    with database.connect(source) as conn, conn.cursor() as cursor:
        cursor.execute(query, [*params, limit])
        values = cursor.fetchall()
    if len(values) >= limit:
        raise AIError('business_data_capacity', '记录过多，请缩小查询范围。', 409)
    return [dict(zip(columns, row)) for row in values]


def reference_rows(source, tenant_id, config, value, *, by_id=False):
    config = reference_config(config)
    key = config['id_column'] if by_id else config['name_column']
    if key in config['filters'] and str(config['filters'][key]) != str(value):
        return []
    return rows(source, config['table'], [config['id_column'], config['name_column']], tenant_id,
                filters={**config['filters'], key: value}, tenant_column=config['tenant_column'],
                global_column=config.get('global_column'), limit=21)


def match_fields(fields, values, source, tenant_id, *, confirming=False, path=''):
    result, matches, issues = dict(values), {}, []
    for field in fields:
        key, kind = field['key'], field['type']
        value = values.get(key)
        location = path + key
        if kind == 'object' and value is not None:
            child, child_matches, child_issues = match_fields(field['children'], value, source, tenant_id,
                confirming=confirming, path=location + '.')
            result[key] = child
            matches.update(child_matches)
            issues.extend(child_issues)
        elif kind == 'object_list' and value is not None:
            result[key] = []
            for i, row in enumerate(value):
                child, child_matches, child_issues = match_fields(field['children'], row, source, tenant_id,
                    confirming=confirming, path=f'{location}[{i}].')
                result[key].append(child)
                matches.update(child_matches)
                issues.extend(child_issues)
        elif kind == 'reference' and value not in (None, ''):
            candidates = reference_rows(source, tenant_id, field['reference'], value, by_id=confirming)
            status = 'matched' if len(candidates) == 1 else 'unmatched' if not candidates else 'ambiguous'
            id_column, name_column = field['reference'].get('id_column', 'id'), field['reference'].get('name_column', 'name')
            matches[location] = {'status': status, 'raw': value,
                'candidates': [{'id': c[id_column], 'name': c[name_column]} for c in candidates]}
            if status == 'matched':
                result[key] = candidates[0][id_column]
            elif confirming:
                raise ValidationError({location: '关联资料不存在或不唯一，请重新确认。'})
            else:
                result[key] = None
                issues.append({'field': location, 'code': status, 'message': '未匹配' if status == 'unmatched' else '匹配到多条记录'})
        if field.get('required') and result.get(key) in (None, '', []):
            issues.append({'field': location, 'code': 'required', 'message': '待补充'})
    return result, matches, issues


def extraction_result(definition, values, tenant_id):
    workflow = definition['workflow']
    connection = connection_for(tenant_id, workflow['connection_id'])
    if connection.revision != workflow['connection_revision'] or connection.data_source.revision != workflow['source_revision']:
        raise AIError('business_config_changed', '业务连接已变更，请按新配置重新提交任务。', 409)
    def needs_reference_lookup(fields):
        return any(field['type'] == 'reference' or needs_reference_lookup(field.get('children', [])) for field in fields)

    # 普通字段和主从表结构只做提取；配置了资料匹配时才需要原系统租户身份。
    tenant = external_tenant(tenant_id, connection.data_source) if needs_reference_lookup(definition['schema']) else None
    values, matches, issues = match_fields(definition['schema'], values, connection.data_source, tenant)
    return {'fields': values, 'matches': matches, 'issues': issues, 'status': 'awaiting_confirmation'}
