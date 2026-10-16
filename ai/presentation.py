"""客户可读的字段名称及失败说明，内部错误码继续保留供诊断使用。"""
import re

CONTRACT_LABELS = {'name': '合同名称', 'party_a': '甲方', 'party_b': '乙方', 'amount': '合同金额',
    'currency': '币种', 'tax_rate': '税率', 'payment_terms': '付款约定', 'performance_period': '履行期限', 'breach_clause': '违约条款'}


def customer_terms(text):
    """仅转换提示文字中的字段标识，不改写用户原文或提取值。"""
    return re.sub(r'\b(' + '|'.join(CONTRACT_LABELS) + r')\b', lambda match: CONTRACT_LABELS[match.group(1)], text)

# 标题、原因、建议动作由服务端固定映射，不直接把内部异常或服务商文本交给客户。
FAILURES = {
    'invalid_output': ('暂时无法整理分析结果', '分析服务返回的内容格式不完整，本次未能生成可用结果。', '请重新分析；如果仍无法完成，请联系管理员。', 'retry'),
    'invalid_response': ('未能读取分析结果', '分析服务返回的内容无法读取，本次没有取得完整结果。', '请稍后重新分析；如果反复出现，请联系管理员检查分析服务。', 'retry'),
    'output_truncated': ('分析结果未完整返回', '分析结果超过了当前服务的输出长度限制。', '请缩小本次资料范围，或联系管理员调整分析服务后重试。', 'create'),
    'empty_response': ('分析服务未返回结果', '本次没有收到可展示的分析内容。', '请重新分析；如果仍无结果，请联系管理员。', 'retry'),
    'reasoning_only': ('分析服务未给出最终结果', '服务完成了部分处理，但没有返回最终分析内容。', '请联系管理员调整分析服务，再重新分析。', 'contact_admin'),
    'provider_timeout': ('分析等待时间过长', '分析服务未在规定时间内返回完整结果。', '请稍后查看或重新分析；重新分析可能再次消耗调用额度。', 'retry'),
    'worker_timeout': ('分析未能按时完成', '本次分析等待过久，系统已结束等待。', '请稍后重新分析；如果反复出现，请联系管理员。', 'retry'),
    'queue_timeout': ('分析任务等待过久', '任务尚未开始处理，等待时间已超过限制。', '请稍后重新分析；如果仍未开始，请联系管理员。', 'retry'),
    'queue_unavailable': ('分析任务暂时无法开始', '后台分析服务暂时不可用。', '请稍后重试，或联系管理员恢复分析服务。', 'retry'),
    'network_unavailable': ('暂时无法连接分析服务', '系统未能正常连接到分析服务。', '请稍后重试；如果持续无法连接，请联系管理员。', 'retry'),
    'rate_limited': ('当前使用人数较多', '分析服务暂时限制了请求数量。', '请稍等片刻后重新分析。', 'retry'),
    'concurrency_limit': ('当前分析任务较多', '已有多项任务正在处理中。', '请等待其他任务完成后再试。', 'retry'),
    'provider_quota': ('分析服务额度不足', '当前分析服务的可用额度不足，无法完成本次分析。', '请联系管理员补充服务额度后重试。', 'contact_admin'),
    'call_limit': ('分析调用额度已用完', '当前可用的分析次数已用完。', '请联系管理员调整额度后再试。', 'contact_admin'),
    'permission_denied': ('无法继续访问这份资料', '账号或资料访问权限已发生变化。', '请确认拥有资料访问权限，再重新提交。', 'create'),
    'input_expired': ('原始分析资料已过期', '用于重新分析的资料已超过保存期限。', '请重新上传文件或填写文本后发起分析。', 'create'),
    'scenario_version_changed': ('请重新提交本次分析', '分析规则已更新，本次任务未能继续执行。', '请重新提交资料进行分析。', 'create'),
}
CONFIGURATION_ERRORS = {'invalid_api_key', 'provider_permission', 'model_unavailable', 'invalid_endpoint',
    'configuration_required', 'configuration_unavailable', 'invalid_configuration', 'unsupported_protocol',
    'ai_disabled', 'scenario_disabled', 'encryption_unavailable', 'credential_unavailable'}


def failure_info(task):
    """兼容旧任务的英文字段报错；不改写历史记录或触发再次调用。"""
    if task.status not in ('failed', 'timed_out'):
        return None
    field = None
    if task.error_code == 'invalid_output':
        match = re.search(r'字段\s+([a-z_]+)[：:]', task.error_message or '')
        field = CONTRACT_LABELS.get(match.group(1)) if match else None
    if field:
        title, message, suggestion, action = (field + '未能完成提取',
            '此前这次提取在核对' + field + '与原文时中断，没有保存可用结果。',
            '请重新提取；新的提取结果中，与原文不一致的内容会保留并标为待确认，由您选择采用。', 'retry')
    elif task.error_code in CONFIGURATION_ERRORS:
        title, message, suggestion, action = ('分析服务暂时不可用', '当前分析服务的连接或配置需要处理。', '请联系管理员检查分析服务，处理后再试。', 'contact_admin')
    else:
        title, message, suggestion, action = FAILURES.get(task.error_code,
            ('本次分析未能完成', '处理资料时发生了问题，本次没有生成可用结果。', '请稍后重试；如果仍未完成，请联系管理员并提供任务编号。', 'retry'))
    can_retry = action == 'retry' and bool(task.encrypted_input)
    if action == 'retry' and not task.encrypted_input:
        action = 'create'
        suggestion = '原始资料已超过保存期限，请重新上传文件或填写文本后发起分析。'
    return {'title': title, 'message': message, 'suggestions': [suggestion], 'field_label': field,
            'next_action': action, 'can_retry': can_retry}
