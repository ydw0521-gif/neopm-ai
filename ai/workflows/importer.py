"""从原系统 AppList 配置导入；同步只生成预览，保存场景才发布新版本。"""
import hashlib
import json
import re
from functools import partial
from rest_framework.exceptions import ValidationError

from ai.errors import AIError
from .data import catalog_table, external_tenant, rows
from .schema import KEY, field_definitions, reference_config

MODEL_TABLES = {'Client': 'base_client', 'Project': 'project', 'ContractCategory': 'contract_category',
    'Province': 'base_province', 'City': 'base_city'}


def optional_filters(source, table):
    meta = catalog_table(source, table, [])
    columns = {c['name'] for c in meta['columns']}
    return {key: False for key in ('is_delete',) if key in columns}


def catalog(connection, tenant_id, *, platform_admin=False):
    source = connection.data_source
    tenant = None if platform_admin else external_tenant(tenant_id, source)
    return rows(source, 'app_list', ['id', 'name', 'object_type'], tenant,
                filters={**optional_filters(source, 'app_list'), 'is_active': True}, global_column='is_global',
                all_tenants=platform_admin)


def infer_reference(source, table, column):
    meta = catalog_table(source, table, [])
    pattern = rf'FOREIGN KEY \({re.escape(column)}\) REFERENCES (?:[A-Za-z_][\w]*\.)?([A-Za-z_][\w]*)\(([A-Za-z_][\w]*)\)'
    for relation in meta.get('relations', []):
        match = re.search(pattern, relation)
        if match:
            return {'table': match[1], 'id_column': match[2]}
    return None


def source_reference(source, table, filters=None):
    meta = catalog_table(source, table, ['id', 'name', 'tenant_id'])
    columns = {c['name'] for c in meta['columns']}
    config = {'table': table, 'filters': {**({'is_delete': False} if 'is_delete' in columns else {}), **(filters or {})}}
    if 'is_active' in columns and next(c['type'] for c in meta['columns'] if c['name'] == 'is_active') == 'boolean':
        config['filters']['is_active'] = True
    if 'is_global' in columns:
        config['global_column'] = 'is_global'
    return config


def preview(connection, tenant_id, app_id, category_id=None, *, platform_admin=False):
    source = connection.data_source
    tenant = None if platform_admin else external_tenant(tenant_id, source)
    read_rows = partial(rows, all_tenants=platform_admin)
    apps = read_rows(source, 'app_list', ['id', 'name', 'object_type'], tenant,
                filters={'id': app_id, 'is_active': True, **optional_filters(source, 'app_list')}, global_column='is_global')
    if len(apps) != 1:
        raise AIError('business_form_missing', '原系统表单不存在或不可用。', 404)
    relations = read_rows(source, 'app_list_relation', ['id', 'name', 'relation_type', 'db_table', 'parent_id'], tenant,
                     filters={'app_id': app_id, **optional_filters(source, 'app_list_relation')}, global_column='is_global')
    entries = read_rows(source, 'app_list_field', ['id', 'app_list_relation_id', 'field_name', 'field_type',
        'interface_field', 'interface_field_name', 'notes', 'is_required', 'object_type', 'object_type_filter',
        'choices', 'filter_field_name', 'filter_value', 'is_pc_bill', 'is_mobile_bill', 'is_calculate'], tenant,
        filters={'app_id': app_id, **optional_filters(source, 'app_list_field')}, global_column='is_global')
    warnings, unresolved = [], []

    def convert(entry, relation):
        key = entry['interface_field'] or entry['field_name'] or ''
        if not KEY.fullmatch(key) or key.endswith('_display') or key in (
                'id', 'tenant_id', 'create_user_id', 'write_user_id', 'applicant_id', 'create_time', 'write_time', 'application_date', 'number'):
            return None
        if entry['is_calculate']:
            warnings.append(f'{key} 是计算字段，请核对新增接口是否自行计算或补充对应参数。')
            unresolved.append(key)
            return None
        if not (entry['is_pc_bill'] or entry['is_mobile_bill']):
            return None
        if entry['field_type'] == '22':
            return None
        kind = {'3': 'number', '4': 'integer', '7': 'date', '9': 'boolean', '10': 'number',
                '12': 'string_list', '13': 'number'}.get(entry['field_type'], 'string')
        field = {'key': key, 'label': entry['interface_field_name'] or key, 'type': kind,
                 'description': (entry['notes'] or '')[:500], 'required': bool(entry['is_required'])}
        if entry['choices']:
            try:
                choices = json.loads(entry['choices'])
                if not isinstance(choices, list) or any(not isinstance(c, dict) or 'value' not in c or 'label' not in c for c in choices):
                    raise ValueError()
                field['choices'] = [{'value': c['value'], 'label': str(c['label'])} for c in choices]
                if choices and entry['field_type'] == '11':
                    types = {type(c['value']) for c in choices}
                    if types == {int}:
                        field['type'] = 'integer'
                    elif types <= {int, float}:
                        field['type'] = 'number'
                    elif types == {bool}:
                        field['type'] = 'boolean'
                    elif types != {str}:
                        warnings.append(f'{key} 的混合选项类型需要核对。')
                        unresolved.append(key)
                if entry['field_type'] == '12' and any(type(c['value']) is not str for c in choices):
                    warnings.append(f'{key} 的多选值不是文本列表，需要核对接口格式。')
                    unresolved.append(key)
            except (ValueError, TypeError, KeyError):
                warnings.append(f'{key} 的选项格式需要人工核对。')
                unresolved.append(key)
        ref = infer_reference(source, relation['db_table'], entry['field_name'] or key) if relation['db_table'] else None
        if entry['object_type']:
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', entry['object_type']):
                warnings.append(f'{key} 的关联表达式需要适配，未自动转换。')
                unresolved.append(key)
            else:
                ref = {'table': entry['object_type']}
        if ref:
            try:
                filters = json.loads(entry['object_type_filter']) if entry['object_type_filter'] else {}
                if not isinstance(filters, dict):
                    raise ValueError()
                if entry['filter_field_name'] or entry['filter_value']:
                    raise ValueError()
                reference = reference_config({**source_reference(source, ref['table'], filters), **ref})
                field.update(type='reference', reference=reference)
            except (AIError, ValidationError, ValueError, TypeError):
                warnings.append(f'{key} 的资料表或过滤条件需要核对，请配置关联规则后再启用执行。')
                unresolved.append(key)
        elif entry['field_type'] in ('5', '6', '8', '14', '15', '16', '20', '21'):
            warnings.append(f'{key} 的控件类型需要人工适配。')
            unresolved.append(key)
        return field

    result = []
    for relation in relations:
        fields = [field for e in entries if e['app_list_relation_id'] == relation['id']
                  and (field := convert(e, relation)) is not None]
        if relation['relation_type'] == 'main':
            result.extend(fields)
        elif fields:
            key = relation['db_table'] or ''
            if not KEY.fullmatch(key):
                raise AIError('business_detail_mapping', '明细表缺少有效参数名，请先完善原表单配置。', 409)
            result.append({'key': key, 'label': relation['name'] or key, 'type': 'object_list', 'children': fields,
                           'description': '接口明细参数名需要与接入方核对。'})
            warnings.append(f'请核对明细 {key} 的接口参数名。')
            unresolved.append(key)
    if category_id:
        if apps[0]['object_type'] != 'contract':
            raise AIError('business_category_invalid', '合同扩展字段只能用于合同表单。', 409)
        category_fields = [f for f in result if f['key'] == 'contract_category_id']
        if len(category_fields) != 1 or category_fields[0]['type'] != 'reference':
            raise AIError('business_category_invalid', '合同表单需配置合同类型关联字段后才能导入扩展字段。', 409)
        category_fields[0]['required'] = True
        category_fields[0]['reference']['filters']['id'] = category_id
        extras = read_rows(source, 'contract_field', ['id', 'name', 'key', 'type', 'is_required', 'base_data_model'], tenant,
                      filters={'contract_category_id': category_id, 'is_active': True})
        children = []
        for extra in extras:
            key = extra['key']
            item = {'key': key, 'label': extra['name'], 'type': {'float': 'number', 'integer': 'integer'}.get(extra['type'], 'string'),
                    'required': extra['is_required'], 'description': '', 'item_id': extra['id']}
            if extra['type'] == 'base_data' and extra['base_data_model'] in MODEL_TABLES:
                item.update(type='reference', reference=source_reference(source, MODEL_TABLES[extra['base_data_model']]), value_format='json_list')
            elif extra['type'] in ('base_data', 'datetime'):
                warnings.append(f'扩展字段 {key} 的基础资料模块或时间格式需要配置。')
                unresolved.append('contract_fields.' + key)
            children.append(item)
        if children:
            result.append({'key': 'contract_fields', 'label': '合同扩展字段', 'type': 'object',
                           'encoding': 'id_value_list', 'children': children, 'required': any(c['required'] for c in children)})
    if not result:
        raise AIError('business_form_unconfigured', '此表单没有可导入字段，可在本系统手动配置字段，无需修改原系统。', 409)
    result = field_definitions(result)
    workflow = {'connection_id': connection.pk, 'connection_revision': connection.revision,
        'source_revision': source.revision, 'app_id': app_id, 'contract_category_id': category_id,
        'create_path': '', 'unresolved': list(dict.fromkeys(unresolved))}
    fingerprint = hashlib.sha256(json.dumps({'fields': result, 'workflow': workflow}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    workflow['import_fingerprint'] = fingerprint
    return {'name': apps[0]['name'], 'output_fields': result, 'workflow': workflow, 'warnings': warnings, 'fingerprint': fingerprint}


def changes(previous, incoming):
    old, new = {f['key']: f for f in previous}, {f['key']: f for f in incoming}
    return {'added': [k for k in new if k not in old], 'removed': [k for k in old if k not in new],
            'changed': [k for k in new if k in old and new[k] != old[k]]}
