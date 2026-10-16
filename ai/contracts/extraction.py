"""保留逐字段证据，单个字段失败不使整份合同失效。"""
from .schema import EXTRACT_LABELS, TERM_FIELDS


def validate(output, sources):
    # 延迟导入，避免 scenarios 注册定义时循环依赖。
    from ai.scenarios import contract_evidence, invalid, normalized
    if not isinstance(output.get('fields'), dict):
        invalid()
    lookup = {source['id']: source for source in sources}
    warnings = output.get('warnings', [])
    warnings = [s[:2000] for s in warnings[:100] if isinstance(s, str)] if isinstance(warnings, list) else []

    def check(key, item):
        if item is None:
            return None
        checked = contract_evidence(key, item, lookup)
        if checked is None:
            warnings.append((EXTRACT_LABELS.get(key) or TERM_FIELDS.get(key, '字段')) + '暂未识别出有效内容。')
            return None
        candidates = item.get('alternatives', [])
        if not isinstance(candidates, list):
            candidates = []
            checked['review_reasons'].append('候选内容格式有误，请核对原文。')
        checked['alternatives'] = [value for candidate in candidates[:20]
                                   if (value := contract_evidence(key, candidate, lookup))]
        if candidates:
            checked['review_reasons'].append('存在冲突或异常候选，请核对后填写。')
        if key == 'tax_rate' or key == 'ratio':
            checked['normalized'] = normalized('tax_rate', checked['raw'])
            if '%' not in checked['raw'] and '％' not in checked['raw']:
                checked['review_reasons'].append('比例没有明确的百分号，请确认百分数口径。')
        elif key == 'amount' or key.endswith('_amount') or key.endswith('_tax'):
            checked['normalized'] = normalized('amount', checked['raw'])
        checked['needs_review'] = bool(checked['review_reasons'])
        checked['safe_to_prefill'] = checked['evidence_verified'] and not checked['needs_review']
        return checked

    fields = {key: check(key, output['fields'].get(key)) for key in EXTRACT_LABELS}
    terms = output.get('terms', [])
    if not isinstance(terms, list):
        terms = []
        warnings.append('付款条款未能完整读取，请核对原文。')
    if len(terms) > 50:
        warnings.append('付款条款超过50条，请拆分合同后重新识别。')
        invalid('付款条款过多，请拆分资料后重新识别。')
    checked_terms = []
    for item in terms:
        if not isinstance(item, dict):
            warnings.append('部分付款条款格式有误，请核对原文。')
            continue
        checked_terms.append({key: check(key, item.get(key)) for key in TERM_FIELDS})
    rates = output.get('tax_rates', [])
    if not isinstance(rates, list) or len(rates) > 20:
        invalid('税率明细格式有误，请核对原文后重试。')
    checked_rates = [value for item in rates if (value := check('tax_rate', item))]
    return {'fields': fields, 'terms': checked_terms, 'tax_rates': checked_rates, 'warnings': warnings,
            'notice': '可确定内容直接预填；缺失、冲突及关联资料需补充。整单确认后才允许保存业务单据。'}
