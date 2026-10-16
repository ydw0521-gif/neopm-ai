"""固定事件目录与白名单元数据，正文只接受统一脱敏后的诊断快照。"""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import uuid

CONTEXT = ContextVar('ops_runtime_context', default={})
EVENTS = {
    'analysis.started': '分析流程开始',
    'input.business_started': '正在读取授权业务资料', 'input.business_completed': '授权业务资料读取完成',
    'file.parse_started': '正在解析文件', 'file.parse_completed': '文件解析完成', 'file.parse_failed': '文件解析失败',
    'task.permissions': '正在核对账号和资料权限', 'task.permissions_checked': '账号和资料权限核对通过',
    'task.prompt_ready': '已整理发送给模型的分析内容', 'task.validated': '分析结果整理完成',
    'web.initialized': 'Web 应用初始化完成',
    'http.completed': 'HTTP 请求处理完成', 'http.failed': 'HTTP 请求处理失败',
    'api.rejected': '请求未通过校验或授权', 'api.unhandled': '接口发生未处理异常',
    'configuration.created': '模型配置已创建', 'configuration.updated': '模型配置已更新',
    'scenario.updated': '场景绑定已更新',
    'input.started': '开始整理分析资料', 'input.completed': '分析资料整理完成',
    'task.created': '分析任务已创建', 'task.reused': '重复请求复用原任务',
    'task.queued': '分析任务已进入队列', 'task.queue_failed': '分析任务入队失败',
    'task.started': '开始执行分析任务', 'task.validation': '开始校验模型输出',
    'task.finished': '分析任务已结束', 'task.cancel_requested': '收到任务取消请求',
    'task.retry_requested': '创建人工重试任务',
    'model.started': '开始调用外部模型', 'model.request': '模型请求内容', 'model.response': '收到模型响应',
    'model.output': '读取模型最终答案',
    'model.succeeded': '模型调用完成', 'model.failed': '模型调用失败',
    'worker.ready': '任务执行器已就绪', 'worker.stopping': '任务执行器正在停止',
    'worker.received': '执行器开始处理队列任务', 'worker.completed': '执行器已完成队列任务处理',
    'worker.failed': '执行器发生异常', 'maintenance.completed': '运行日志到期清理完成',
    'framework.event': '框架运行事件',
}


def uuid_value(value):
    """只接受有效关联编号，不保存任意客户端字符串。"""
    try:
        return str(uuid.UUID(str(value))) if value else None
    except (ValueError, TypeError, AttributeError):
        return None


def update_context(**values):
    """只更新已进入请求/任务作用域的上下文，不修改默认空上下文。"""
    current = CONTEXT.get()
    if current:
        current.update(values)


@contextmanager
def log_context(**values):
    """请求和任务使用独立上下文，退出时恢复，防止线程或租户串联。"""
    merged = {**CONTEXT.get(), **values}
    token = CONTEXT.set(merged)
    try:
        yield merged
    finally:
        CONTEXT.reset(token)


def emit(event_code, *, level='INFO', source=None, exc=None, **metadata):
    """只记录目录内事件；异常仅由日志格式器提取类型和调用位置。"""
    if event_code not in EVENTS:
        raise ValueError('Unknown runtime event code')
    context = dict(CONTEXT.get())
    for key in ('tenant_id', 'actor_id', 'request_id', 'task_id'):
        if key in metadata:
            context[key] = metadata.pop(key)
    if source:
        context['source'] = source
    if context.get('attempt_id') and 'attempt_id' not in metadata:
        metadata['attempt_id'] = context['attempt_id']
    exception = None
    if exc:
        from .logging import safe_stack
        exception = safe_stack((type(exc), exc, exc.__traceback__))
    logging.getLogger('neopm.runtime').log(getattr(logging, level, logging.INFO), EVENTS[event_code],
        extra={'ops_event': event_code, 'ops_context': context, 'ops_metadata': metadata,
               'ops_exception': exception})
