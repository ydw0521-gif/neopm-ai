"""确定性预填：只采用可信证据、授权的唯一精确候选或明确的用户输入。"""
import re
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from ai.errors import AIError
from ai.scenarios import normalized
from .schema import ENUMS, FIELDS, TERM_FIELDS

CENT = Decimal('0.01')
MAX_AMOUNT = Decimal('999999999999999.99')


def decimal_value(value, percentage=False):
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError()
    if len(str(value)) > 100:
        raise ValueError()
    result = normalized('tax_rate' if percentage else 'amount', str(value))
    if result is None:
        raise ValueError()
    number = Decimal(result)
    if not number.is_finite() or number < 0 or number > (100 if percentage else MAX_AMOUNT):
        raise ValueError()
    # 不悄悄截断用户输入的小数，单位换算完成后检验精度。
    if number != number.quantize(Decimal('0.0001') if percentage else CENT):
        raise ValueError()
    return format(number, 'f') if percentage else format(number.quantize(CENT), '.2f')


def normalize(spec, value):
    if value is None or value == '':
        return None
    kind = spec['type']
    if kind == 'reference':
        if isinstance(value, bool) or not isinstance(value, (int, str)) or not re.fullmatch(r'[1-9][0-9]{0,17}', str(value)):
            raise ValueError()
        return int(value)
    if kind in ('money', 'percent'):
        return decimal_value(value, kind == 'percent')
    if not isinstance(value, str) or len(value) > (8000 if kind == 'longtext' else 500):
        raise ValueError()
    value = value.strip()
    if kind in ENUMS:
        if value not in ENUMS[kind]:
            raise ValueError()
        return ENUMS[kind][value]
    if kind == 'date':
        # 只转换明确的完整日期。相对日期、缺年、范围不猜测。
        match = re.fullmatch(r'(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?', value)
        if not match:
            raise ValueError()
        return date(*map(int, match.groups())).isoformat()
    if kind == 'account':
        value = re.sub(r'[\s-]', '', value)
        if not re.fullmatch(r'[A-Za-z0-9]{4,64}', value):
            raise ValueError()
    return value or None


def validate_edits(values):
    if not isinstance(values, dict) or set(values) - FIELDS.keys():
        raise AIError('invalid_draft_fields', '包含不支持的台账字段。')
    result = {}
    for key, value in values.items():
        try:
            result[key] = normalize(FIELDS[key], value)
        except (ValueError, InvalidOperation, OverflowError):
            raise AIError('invalid_draft_value', FIELDS[key]['label'] + '格式不正确，请使用明确的文本、日期或数值。') from None
    return result


def normalize_terms(items):
    if not isinstance(items, list) or len(items) > 50:
        raise AIError('invalid_terms', '付款条款最多50条，必须为列表。')
    result = []
    for item in items:
        if not isinstance(item, dict) or set(item) - TERM_FIELDS.keys():
            raise AIError('invalid_terms', '付款条款包含不支持的字段。')
        row = {}
        for key in TERM_FIELDS:
            spec = {'type': ('percent' if key == 'ratio' else 'money' if key == 'amount'
                             else 'date' if key.endswith('_date') else 'longtext')}
            try:
                row[key] = normalize(spec, item.get(key))
            except (ValueError, InvalidOperation, OverflowError):
                raise AIError('invalid_terms', '付款条款的' + TERM_FIELDS[key] + '格式不正确。') from None
        result.append(row)
    return result


def build(document, context, adapter, user, tenant_id, target):
    extraction, edits = document['extraction'], document.get('edits', {})
    values, fields, issues = {}, {}, []

    def issue(field, code, message, blocking=True):
        issues.append({'field': field, 'code': code, 'message': message, 'blocking': blocking})

    for key, spec in FIELDS.items():
        config = context['fields'].get(key, {})
        item = extraction['fields'].get(spec['extract_key'])
        state = {'label': spec['label'], 'type': spec['type'], 'required': bool(config.get('required', key == 'name')),
                 'writable': config.get('writable', True), 'value': None, 'status': 'missing',
                 'evidence': item, 'candidates': [], 'reasons': []}
        fields[key] = state
        supplied = key in edits
        default = key in context['defaults']
        raw = item.get('raw') if item else None
        if supplied:
            candidate, origin = edits[key], 'manual'
        elif default:
            candidate, origin = context['defaults'][key], 'context'
        elif item and item.get('safe_to_prefill'):
            candidate, origin = raw, 'recognized'
        else:
            candidate, origin = None, 'missing'
            if item:
                state['status'] = 'needs_review'
                state['reasons'] = item.get('review_reasons') or ['请核对原文后填写。']
        if not state['writable']:
            if supplied:
                issue(key, 'read_only', spec['label'] + '由业务系统控制，不能修改。')
            candidate, origin = context['defaults'].get(key), 'context'
        if spec['type'] == 'reference' and (candidate is not None or raw or context.get('list_missing_candidates')):
            selected_id = None
            if origin in ('manual', 'context') and candidate is not None:
                try:
                    selected_id = normalize(spec, candidate)
                except ValueError:
                    issue(key, 'invalid_reference', spec['label'] + '的业务标识无效。')
            rows = adapter.candidates(user, tenant_id, target, key, raw or '', selected_id, context)
            if not isinstance(rows, list):
                raise AIError('invalid_business_candidates', '业务资料候选格式有误。', 503)
            truncated = len(rows) > 20
            rows = rows[:20]
            for row in rows:
                if (not isinstance(row, dict) or isinstance(row.get('id'), bool)
                        or not isinstance(row.get('id'), int) or row['id'] <= 0
                        or not isinstance(row.get('label'), str) or len(row['label']) > 500):
                    raise AIError('invalid_business_candidates', '业务资料候选格式有误。', 503)
            state['candidates'] = [{'id': row['id'], 'label': row['label']} for row in rows]
            matches = ([row for row in rows if row['id'] == selected_id] if selected_id else
                       [row for row in rows if row.get('match') == 'exact'])
            if (supplied or default) and candidate is None:
                matches = []
                state['status'] = origin
            if not supplied and not default and origin != 'recognized':
                matches = []  # 无证据或冲突名称只能展示候选，不能自动采用。
            if len(matches) == 1 and not truncated:
                state.update(value=matches[0]['id'], status=origin if selected_id else 'matched')
                if key == 'tax_rate_id' and matches[0].get('percentage') is not None:
                    state['percentage'] = decimal_value(matches[0]['percentage'], True)
            elif candidate is not None or (raw and not supplied and not default):
                state['status'] = 'ambiguous' if len(matches) > 1 or truncated else 'unmatched'
                state['reasons'].append('请从有权限的基础资料中确认；系统未创建新资料。')
        elif candidate is not None:
            try:
                state.update(value=normalize(spec, candidate), status=origin)
            except (ValueError, InvalidOperation, OverflowError):
                state.update(status='needs_review', reasons=[spec['label'] + '尚未转换为有效值，请手动确认。'])
        values[key] = state['value']

    # 税率的数值必须与已选业务税率一致，不用相似名称猜税率。
    selected_rate = fields['tax_rate_id'].get('percentage')
    if selected_rate is not None:
        if values['tax_rate_percent'] is None:
            values['tax_rate_percent'] = selected_rate
            fields['tax_rate_percent'].update(value=selected_rate, status='context')
        elif Decimal(values['tax_rate_percent']) != Decimal(selected_rate):
            issue('tax_rate_id', 'tax_rate_conflict', '税率数值与所选业务税率不一致。')

    known_rates = set()
    uncertain_rates = False
    rate_evidence = extraction.get('tax_rates', []) + [extraction['fields'].get('tax_rate')]
    for item in rate_evidence:
        if item is None:
            continue
        if item.get('safe_to_prefill'):
            try:
                known_rates.add(Decimal(decimal_value(item['raw'], True)))
            except (ValueError, InvalidOperation):
                uncertain_rates = True
        else:
            uncertain_rates = True
    mixed_tax = len(known_rates) > 1
    manually_confirmed_rate = (edits.get('tax_rate_percent') is not None or
                               (edits.get('tax_rate_id') is not None and selected_rate is not None))
    if uncertain_rates and manually_confirmed_rate and not mixed_tax:
        uncertain_rates = False
        issue('tax_rate_id', 'tax_rate_manually_confirmed', '税率已由用户填写，请在整单确认时复核原文口径。', False)
    if mixed_tax:
        issue('tax_rate_id', 'mixed_tax_rates', '合同包含多种税率，请按业务规则拆分或补充税额，不采用单一税率反算。')
    if uncertain_rates:
        issue('tax_rate_id', 'uncertain_tax_rates', '税率原文或口径待核对，暂不自动反算税额。')

    def put(key, value):
        text = format(value.quantize(CENT, rounding=ROUND_HALF_UP), '.2f')
        if value < 0 or value > MAX_AMOUNT:
            issue(key, 'invalid_amount', '金额超出有效范围。')
            return
        if values.get(key) is None and key not in edits:
            values[key] = text
            fields[key].update(value=text, status='computed')
        elif values.get(key) is not None and abs(Decimal(values[key]) - Decimal(text)) > CENT:
            issue(key, 'amount_conflict', fields[key]['label'] + '与金额计算结果不一致。')

    basis = values['amount_basis']
    if values['amount'] is not None and basis:
        put('including_tax_amount' if basis == 'gross' else 'excluding_tax_amount', Decimal(values['amount']))
    elif values['amount'] is None and basis and 'amount' not in edits:
        source = values['including_tax_amount' if basis == 'gross' else 'excluding_tax_amount']
        if source is not None:
            put('amount', Decimal(source))

    def calculate(gross, net, tax, rate):
        g, n, t = [Decimal(values[key]) if values[key] is not None else None for key in (gross, net, tax)]
        if g is not None and n is not None:
            put(tax, g - n)
        elif g is not None and t is not None:
            put(net, g - t)
        elif n is not None and t is not None:
            put(gross, n + t)
        elif rate is not None and not mixed_tax and not uncertain_rates:
            factor = Decimal(1) + Decimal(rate) / 100
            if g is not None:
                computed_net = (g / factor).quantize(CENT, rounding=ROUND_HALF_UP)
                put(net, computed_net)
                put(tax, g - computed_net)
            elif n is not None:
                computed_gross = (n * factor).quantize(CENT, rounding=ROUND_HALF_UP)
                put(gross, computed_gross)
                put(tax, computed_gross - n)
        # 已提供三项同时还要核对税率；不能仅验证三项相加。
        if rate is not None and not mixed_tax and not uncertain_rates and values[gross] is not None and values[net] is not None:
            expected = (Decimal(values[gross]) / (1 + Decimal(rate) / 100)).quantize(CENT, rounding=ROUND_HALF_UP)
            if abs(Decimal(values[net]) - expected) > CENT:
                issue(net, 'amount_rate_conflict', '含税、不含税金额与税率不一致，请核对合同口径。')

    calculate('including_tax_amount', 'excluding_tax_amount', 'tax_amount', values['tax_rate_percent'])
    if context.get('initial_contract') and values['contract_nature'] == '1':
        for dest, src in (('total_amount', 'including_tax_amount'), ('total_amount_tax', 'tax_amount'),
                          ('total_amount_without_tax', 'excluding_tax_amount')):
            if values[src] is not None:
                put(dest, Decimal(values[src]))
    calculate('total_amount', 'total_amount_without_tax', 'total_amount_tax', values['tax_rate_percent'])
    if values['contract_nature'] == '2' and values['parent_contract_id'] is None:
        issue('parent_contract_id', 'parent_required', '补充合同必须关联有权限的原合同。')
    for key, state in fields.items():
        if state['required'] and values[key] is None:
            issue(key, 'required', state['label'] + '不能为空。')
        elif state['status'] in ('needs_review', 'unmatched', 'ambiguous'):
            issue(key, 'review_needed', state['label'] + '待核对或匹配。',
                  bool(state['required']) or edits.get(key) is not None)

    if document.get('terms_edited'):
        terms = normalize_terms(document.get('terms', []))
    else:
        terms = []
        for index, row in enumerate(extraction.get('terms', [])):
            result = {}
            for key in TERM_FIELDS:
                evidence = row.get(key)
                raw = evidence['raw'] if evidence and evidence.get('safe_to_prefill') else None
                try:
                    result[key] = normalize_terms([{key: raw}])[0][key]
                except AIError:
                    result[key] = None
                if evidence and (result[key] is None or not evidence.get('safe_to_prefill')):
                    issue(f'terms.{index}.{key}', 'term_review', '付款条款中的' + TERM_FIELDS[key] + '待核对。')
            terms.append(result)
    for index, row in enumerate(terms):
        if not row.get('condition'):
            issue(f'terms.{index}.condition', 'term_condition_required', '付款条款必须有明确的条件说明。')
        if row.get('start_date') and row.get('end_date') and row['start_date'] > row['end_date']:
            issue(f'terms.{index}.end_date', 'term_date_order', '付款条款的结束日期早于开始日期。')
    if context.get('terms_required') and not terms:
        issue('terms', 'terms_required', '请补充付款条款。')
    ratios = [Decimal(row['ratio']) for row in terms if row.get('ratio') is not None]
    if sum(ratios) > 100:
        issue('terms', 'ratio_review', '条款比例合计超过100%，请核对是否包含累计比例或重复节点。', False)
    extra_issues = adapter.validate(user, tenant_id, target, values, terms, context)
    if not isinstance(extra_issues, list) or len(extra_issues) > 200:
        raise AIError('invalid_business_validation', '业务校验结果不可用。', 503)
    for item in extra_issues:
        if (not isinstance(item, dict) or not isinstance(item.get('message'), str)
                or not isinstance(item.get('blocking'), bool)):
            raise AIError('invalid_business_validation', '业务校验结果不可用。', 503)
        issues.append({key: item.get(key, '') for key in ('field', 'code', 'message', 'blocking')})
    return {'fields': fields, 'values': values, 'terms': terms, 'issues': issues,
            'warnings': extraction.get('warnings', []), 'schema_version': context['schema_version'],
            'business_connected': context.get('connected') is True,
            'can_save': context.get('connected') is True and not any(item['blocking'] for item in issues),
            'business_saved': False,
            'notice': '草稿尚未创建业务单据。确认保存会重新校验权限、基础资料和业务规则，审批另行操作。'}
