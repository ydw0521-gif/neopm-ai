"""场景结构的公共校验；不接受执行脚本或任意表达式。"""
import math
import re
from datetime import date

from rest_framework.exceptions import ValidationError

KEY = re.compile(r'^[a-z][a-z0-9_]{0,49}$')
IDENTIFIER = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,62}$')
TYPES = ('string', 'number', 'integer', 'boolean', 'string_list', 'date', 'reference', 'object', 'object_list')


def reference_config(value):
    allowed = {'table', 'id_column', 'name_column', 'tenant_column', 'filters', 'global_column'}
    if not isinstance(value, dict) or set(value) - allowed or not value.get('table'):
        raise ValidationError('关联资料配置无效。')
    result = {'id_column': 'id', 'name_column': 'name', 'tenant_column': 'tenant_id', 'filters': {}, **value}
    for key in ('table', 'id_column', 'name_column', 'tenant_column', 'global_column'):
        if key in result and not IDENTIFIER.fullmatch(str(result[key])):
            raise ValidationError('关联资料表名或字段名无效。')
    filters = result['filters']
    if not isinstance(filters, dict) or len(filters) > 12 or any(
            not IDENTIFIER.fullmatch(str(k)) or type(v) not in (str, int, bool) for k, v in filters.items()):
        raise ValidationError('关联资料过滤条件仅支持字段与固定值的精确匹配。')
    return result


def field_definitions(fields, depth=0, budget=None):
    budget = budget if budget is not None else [0]
    if not isinstance(fields, list) or not fields or depth > 3:
        raise ValidationError('请配置输出字段；明细嵌套最多三层。')
    keys, targets, result = set(), set(), []
    allowed = {'key', 'label', 'type', 'description', 'required', 'target', 'reference', 'choices', 'children', 'encoding', 'item_id', 'value_format'}
    for entry in fields:
        budget[0] += 1
        if budget[0] > 5000 or not isinstance(entry, dict) or set(entry) - allowed:
            raise ValidationError('字段配置无效或过大。')
        item = {'description': '', 'required': False, **entry}
        key, label, kind = item.get('key'), item.get('label'), item.get('type')
        target = item.get('target') or key
        if not isinstance(key, str) or not KEY.fullmatch(key) or key in keys:
            raise ValidationError('输出字段名无效或重复。')
        if not isinstance(target, str) or not KEY.fullmatch(target) or target in targets:
            raise ValidationError('接口参数名无效或重复。')
        if not isinstance(label, str) or not label.strip() or len(label) > 100 or kind not in TYPES:
            raise ValidationError('字段名称或类型无效。')
        if type(item['required']) is not bool or not isinstance(item['description'], str) or len(item['description']) > 500:
            raise ValidationError('字段必填标记或取值说明无效。')
        if kind == 'reference':
            item['reference'] = reference_config(item.get('reference'))
        elif 'reference' in item:
            raise ValidationError('只有关联资料字段可以配置匹配规则。')
        if kind in ('object', 'object_list'):
            item['children'] = field_definitions(item.get('children'), depth + 1, budget)
        elif item.get('children'):
            raise ValidationError('只有明细字段可以配置子字段。')
        if 'encoding' in item and (kind != 'object' or item['encoding'] != 'id_value_list'
                                  or any(type(c.get('item_id')) is not int or c['item_id'] <= 0 for c in item['children'])):
            raise ValidationError('ID/value 参数结构必须为对象，且每个子字段需有固定资料字段 ID。')
        if 'item_id' in item and (type(item['item_id']) is not int or item['item_id'] <= 0):
            raise ValidationError('扩展字段 ID 必须为正整数。')
        if 'value_format' in item and item['value_format'] not in ('text', 'json_list'):
            raise ValidationError('扩展字段值格式无效。')
        choices = item.get('choices', [])
        if not isinstance(choices, list) or len(choices) > 200 or any(
                not isinstance(c, dict) or set(c) != {'value', 'label'} or type(c['value']) not in (str, int, float, bool)
                or (isinstance(c['value'], float) and not math.isfinite(c['value']))
                or not isinstance(c['label'], str) for c in choices):
            raise ValidationError('选项必须是包含 value 和 label 的列表。')
        keys.add(key)
        targets.add(target)
        result.append(item)
    return result


def values_for(fields, values, *, extraction=False, path=''):
    """提取允许 null；确认强制必填、类型和选项，所有层级拒绝额外字段。"""
    if not isinstance(values, dict) or set(values) - {f['key'] for f in fields}:
        raise ValidationError({path or 'fields': '包含未配置字段或不是对象。'})
    result = {}
    for field in fields:
        key, kind = field['key'], field['type']
        value = values.get(key)
        location = path + key
        if value is None or (isinstance(value, str) and not value.strip()):
            if not extraction and field.get('required'):
                raise ValidationError({location: '此项必填。'})
            result[key] = None
            continue
        valid = True
        if kind in ('string', 'date') or (kind == 'reference' and extraction):
            valid = isinstance(value, str) and len(value) <= 8000
            if kind == 'date' and valid:
                try:
                    valid = date.fromisoformat(value).isoformat() == value
                except ValueError:
                    valid = False
        elif kind == 'reference':
            valid = type(value) in (str, int) and len(str(value)) <= 128
        elif kind == 'integer':
            valid = type(value) is int
        elif kind == 'number':
            valid = type(value) in (int, float) and (type(value) is int or math.isfinite(value))
        elif kind == 'boolean':
            valid = type(value) is bool
        elif kind == 'string_list':
            valid = isinstance(value, list) and len(value) <= 100 and all(isinstance(v, str) and len(v) <= 8000 for v in value)
            if valid and not extraction and field.get('required') and not value:
                raise ValidationError({location: '请至少选择一项。'})
        elif kind == 'object':
            valid = isinstance(value, dict)
            if valid:
                value = values_for(field['children'], value, extraction=extraction, path=location + '.')
        elif kind == 'object_list':
            valid = isinstance(value, list) and len(value) <= 100
            if valid:
                if not extraction and field.get('required') and not value:
                    raise ValidationError({location: '请至少填写一条明细。'})
                value = [values_for(field['children'], row, extraction=extraction, path=f'{location}[{i}].') for i, row in enumerate(value)]
        if not valid:
            raise ValidationError({location: '字段类型或格式不正确。'})
        if not extraction and field.get('choices'):
            selected = value if kind == 'string_list' else [value]
            if any(not any(type(v) is type(c['value']) and v == c['value'] for c in field['choices']) for v in selected):
                raise ValidationError({location: '请选择有效选项。'})
        result[key] = value
    return result


def payload_for(fields, values):
    import json
    result = {}
    for field in fields:
        value = values[field['key']]
        if value is not None and field['type'] == 'object_list':
            value = [payload_for(field['children'], row) for row in value]
        elif value is not None and field['type'] == 'object':
            if field.get('encoding') == 'id_value_list':
                value = [{'id': c['item_id'], 'value': (
                    json.dumps([value[c['key']]], ensure_ascii=False) if c.get('value_format') == 'json_list'
                    else str(value[c['key']]))} for c in field['children'] if value[c['key']] not in (None, '')]
            else:
                value = payload_for(field['children'], value)
        result[field.get('target') or field['key']] = value
    return result
