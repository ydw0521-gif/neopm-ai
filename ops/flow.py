"""旧业务步骤与历史展示兼容映射；新增普通日志无需在此登记。"""
SCENARIOS = {'contract_extract': '合同信息提取', 'project_summary': '项目跟进总结', 'connection_test': '模型连接测试'}
STEPS = {
    'insights.query.started': ('business', 'insights', '开始问数', '开始处理智能问数'),
    'insights.query.stage': ('business', 'insights', '问数处理进度', '问数处理进度已更新'),
    'insights.query.succeeded': ('business', 'insights', '问数完成', '智能问数处理完成'),
    'insights.query.failed': ('business', 'insights', '问数失败', '智能问数处理失败'),
    'insights.query.expired': ('business', 'insights', '问数超时', '问数等待超时'),
    'insights.query.summary_failed': ('business', 'insights', '结果解读不可用', '查询数据已保留，结果解读暂不可用'),
    'knowledge.ingest.queued': ('business', 'knowledge', '知识文档等待处理', '知识文档等待处理'),
    'knowledge.ingest.started': ('business', 'knowledge', '开始处理知识文档', '开始处理知识文档'),
    'knowledge.ingest.succeeded': ('business', 'knowledge', '知识文档待发布', '知识文档待发布'),
    'knowledge.ingest.failed': ('business', 'knowledge', '知识文档处理失败', '知识文档处理失败'),
    'knowledge.published': ('business', 'knowledge', '知识文档已发布', '知识文档已发布'),
    'knowledge.search.started': ('business', 'knowledge', '开始知识检索', '开始知识检索'),
    'knowledge.search.succeeded': ('business', 'knowledge', '知识检索完成', '知识检索完成'),
    'knowledge.search.failed': ('business', 'knowledge', '知识检索失败', '知识检索失败'),

    'agent.run.started': ('business', 'agent', '助手开始处理', '助手开始本轮处理'),
    'agent.run.succeeded': ('business', 'agent', '助手处理成功', '助手本轮处理成功'),
    'agent.run.failed': ('business', 'agent', '助手处理失败', '助手本轮处理失败'),
    'agent.tool.started': ('business', 'tool', '开始调用工具', '开始调用工具'),
    'agent.tool.succeeded': ('business', 'tool', '工具调用成功', '工具调用成功'),
    'agent.tool.failed': ('business', 'tool', '工具调用失败', '工具调用失败'),
    'analysis.started': ('business', 'accept', '受理分析', '分析流程开始'),
    'input.started': ('business', 'input', '整理资料', '正在整理分析资料'),
    'input.business_started': ('business', 'business_data', '读取业务资料', '正在读取授权业务资料'),
    'input.business_completed': ('business', 'business_data', '读取业务资料', '授权业务资料读取完成'),
    'file.parse_started': ('business', 'file_parse', '解析文件', '正在解析文件'),
    'file.parse_completed': ('business', 'file_parse', '解析文件', '文件解析完成'),
    'file.parse_failed': ('business', 'file_parse', '解析文件', '文件解析失败'),
    'input.completed': ('business', 'input', '整理资料', '分析资料整理完成'),
    'task.created': ('business', 'create', '创建任务', '分析任务已创建'),
    'task.reused': ('business', 'create', '复用任务', '相同请求复用已有任务'),
    'task.queued': ('business', 'queue', '等待执行', '分析任务已进入队列'),
    'task.queue_failed': ('business', 'queue', '等待执行', '分析任务入队失败'),
    'task.started': ('business', 'execute', '开始分析', '开始执行分析任务'),
    'task.permissions': ('business', 'permissions', '核对资料权限', '正在核对账号和资料权限'),
    'task.permissions_checked': ('business', 'permissions', '核对资料权限', '账号和资料权限核对通过'),
    'task.prompt_ready': ('business', 'prepare_model', '准备模型内容', '已整理发送给模型的分析内容'),
    'model.started': ('business', 'model', '调用模型', '开始调用外部模型'),
    'model.succeeded': ('business', 'model', '调用模型', '外部模型调用完成'),
    'model.failed': ('business', 'model', '调用模型', '外部模型调用失败'),
    'task.validation': ('business', 'validate', '整理分析结果', '正在整理并核对模型分析结果'),
    'task.validated': ('business', 'validate', '整理分析结果', '分析结果整理完成'),
    'task.finished': ('business', 'finish', '流程结束', '分析流程已结束'),
    'task.cancel_requested': ('business', 'cancel', '取消分析', '收到取消分析请求'),
    'task.retry_requested': ('business', 'retry', '重新分析', '收到重新分析请求'),
    'api.rejected': ('business', 'check_request', '校验请求', '请求校验未通过'),
    'api.unhandled': ('business', 'handle_request', '处理请求', '处理请求时发生异常'),
}
ERROR_REASONS = {
    'unsupported_file': '文件类型不支持', 'invalid_file': '文件损坏或格式不符',
    'encrypted_file': '文件已加密', 'ocr_required': '文件含扫描页，需先识别文字',
    'empty_file': '文件没有可分析文字', 'file_too_large': '文件大小或页数超出限制',
    'context_too_large': '资料文字超出本次分析范围', 'invalid_input': '提交参数不符合要求',
    'permission_denied': '账号或资料权限不可用', 'provider_timeout': '等待模型响应超时',
    'output_truncated': '模型返回内容被截断', 'invalid_output': '模型返回格式无法整理',
    'invalid_response': '模型返回结构无法读取', 'reasoning_only': '模型未返回最终答案',
    'empty_response': '模型未返回答案', 'invalid_api_key': '模型服务凭证无效',
    'provider_quota': '模型服务余额或额度不足', 'rate_limited': '模型服务限流',
    'network_unavailable': '无法连接模型服务', 'queue_unavailable': '任务队列不可用',
    'internal_error': '发生内部异常，请查看调用位置', 'worker_timeout': '分析执行超时',
}


def category_for(code):
    if code in STEPS:
        return STEPS[code][0]
    if code.startswith('http.'):
        return 'http'
    if code in ('model.request', 'model.response', 'model.output'):
        return 'exchange'
    return 'system'


def describe(code, metadata):
    """保持旧记录可读，未知事件不猜测业务步骤。"""
    category = category_for(code)
    _, step, label, message = STEPS.get(code, (category, category, {'http': '接口访问', 'exchange': '模型请求响应', 'system': '系统运行'}.get(category, '业务处理'), ''))
    scenario = SCENARIOS.get(metadata.get('scenario'), '分析任务')
    if code in ('analysis.started', 'task.started'):
        message = scenario + ('流程开始' if code == 'analysis.started' else '开始执行')
    elif code.startswith('file.parse_') and metadata.get('file_name'):
        message += '：' + metadata['file_name']
    elif code == 'input.completed':
        message += '，共 ' + str(metadata.get('source_count', 0)) + ' 份来源'
    elif code == 'task.validated' and 'recognized_count' in metadata:
        message += '：识别 ' + str(metadata['recognized_count']) + ' 项，其中 ' + str(metadata.get('review_count', 0)) + ' 项待确认'
    elif code == 'task.finished':
        status = metadata.get('status')
        message = scenario + {'succeeded': '流程完成', 'failed': '流程失败', 'cancelled': '已取消', 'timed_out': '执行超时'}.get(status, '流程已结束')
        failed = metadata.get('failed_step')
        labels = {'input': '读取分析资料', 'permissions': '核对资料权限', 'configure': '确认模型配置',
                  'prepare_model': '准备模型内容', 'model': '调用模型', 'validate': '整理分析结果', 'execute': '执行分析'}
        if status in ('failed', 'timed_out') and failed in labels:
            step, label = failed, labels[failed]
            message += '（' + label + '）'
    reason = ERROR_REASONS.get(metadata.get('error_code'))
    if code.startswith('agent.tool.') and metadata.get('tool_name'):
        message += '：' + metadata['tool_name']
    if reason and code in ('file.parse_failed', 'model.failed', 'task.finished', 'task.queue_failed', 'api.rejected'):
        message += '：' + reason
    return {'category': category, 'step': step, 'step_label': label, 'description': message}
