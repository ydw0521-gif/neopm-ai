"""从用户选择的业务表结构生成场景预览，不读取业务记录或固定表单配置表。"""
import hashlib
import json
import re

from rest_framework.exceptions import ValidationError

from .data import catalog_table
from .schema import KEY, field_definitions


def catalog(connection, tenant_id, *, platform_admin=False):
    source = connection.data_source
    return [catalog_table(source, table['name'], []) for table in source.metadata if table.get('enabled', True)]


def selected_table(source, table, columns):
    if not isinstance(columns, list) or not columns or any(not isinstance(c, str) for c in columns):
        raise ValidationError('请至少选择一个字段。')
    if len(columns) != len(set(columns)):
        raise ValidationError('所选字段不能重复。')
    return catalog_table(source, table, columns)


def field_key(name):
    normalized = re.sub('[^a-z0-9_]', '_', name.lower())
    if KEY.fullmatch(normalized):
        return normalized
    base = normalized if re.match('[a-z]', normalized) else 'field_' + normalized
    return base[:40] + '_' + hashlib.sha256(name.encode()).hexdigest()[:8]


def table_fields(source, table, columns, warnings):
    meta = selected_table(source, table, columns)
    by_name = {column['name']: column for column in meta['columns']}
    result, keys = [], set()
    for name in columns:
        column = by_name[name]
        key = field_key(name)
        if key in keys:
            key = key[:40] + '_' + hashlib.sha256(name.encode()).hexdigest()[:8]
        if key in keys:
            raise ValidationError('字段名转换后重复，请分开导入并调整 API 字段名。')
        keys.add(key)
        kind = column['type'].lower()
        if re.fullmatch(r'(smallint|integer|bigint|int[248]?)', kind):
            output_type = 'integer'
        elif re.match(r'^(numeric|decimal|real|double precision|float[48]?|money)(\(|$)', kind):
            output_type = 'number'
        elif kind in ('boolean', 'bool'):
            output_type = 'boolean'
        elif kind == 'date':
            output_type = 'date'
        elif kind in ('text[]', 'character varying[]', 'varchar[]'):
            output_type = 'string_list'
        else:
            output_type = 'string'
            if kind in ('json', 'jsonb') or kind.endswith('[]'):
                warnings.append(f'{table}.{name} 默认按文本导入，可在输出字段中配置为分组或明细。')
        result.append({'key': key, 'label': (column.get('description') or name)[:100],
            'description': column.get('description', '')[:500], 'type': output_type, 'required': False})
    return meta, result


def preview(connection, tenant_id, table, columns, details=None, *, platform_admin=False):
    source = connection.data_source
    warnings = []
    meta, fields = table_fields(source, table, columns, warnings)
    details = details or []
    if not isinstance(details, list):
        raise ValidationError('明细表配置必须是列表。')
    for detail in details:
        detail_meta, children = table_fields(source, detail['table'], detail['columns'], warnings)
        fields.append({'key': detail['key'], 'label': (detail.get('label') or detail_meta.get('description') or detail['table'])[:100],
            'type': 'object_list', 'children': children, 'required': False})
    fields = field_definitions(fields)
    workflow = {'connection_id': connection.pk, 'connection_revision': connection.revision,
        'source_revision': source.revision, 'table': table, 'columns': columns, 'details': details,
        'create_path': '', 'unresolved': []}
    fingerprint = hashlib.sha256(json.dumps({'fields': fields, 'workflow': workflow}, sort_keys=True,
        ensure_ascii=False).encode()).hexdigest()
    workflow['import_fingerprint'] = fingerprint
    return {'name': (meta.get('description') or table)[:100], 'output_fields': fields, 'workflow': workflow,
        'warnings': warnings, 'fingerprint': fingerprint}


def changes(previous, incoming):
    old, new = {f['key']: f for f in previous}, {f['key']: f for f in incoming}
    return {'added': [k for k in new if k not in old], 'removed': [k for k in old if k not in new],
            'changed': [k for k in new if k in old and new[k] != old[k]]}
