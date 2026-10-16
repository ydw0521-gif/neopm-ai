"""日志上下文与兼容写入接口；事件编号可选，无需集中注册。"""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import re
import uuid

CONTEXT = ContextVar('ops_runtime_context', default={})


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


def emit(event_code=None, *, message=None, level='INFO', source=None, exc=None, **metadata):
    """可直接传 message；旧 event_code 仅用于关联和筛选，不再维护事件白名单。"""
    event_code = event_code or 'application.log'
    if not re.fullmatch(r'[a-zA-Z0-9_.-]{1,80}', event_code):
        event_code = 'application.log'
    context = dict(CONTEXT.get())
    for key in ('tenant_id', 'actor_id', 'request_id', 'task_id'):
        if key in metadata:
            context[key] = metadata.pop(key)
    if source:
        context['source'] = source
    if context.get('attempt_id') and 'attempt_id' not in metadata:
        metadata['attempt_id'] = context['attempt_id']
    for key in ('conversation_id', 'agent_run_id', 'tool_call_id', 'tool_name', 'tool_module'):
        if context.get(key) and key not in metadata:
            metadata[key] = context[key]
    exception = None
    if exc:
        from .logging import safe_stack
        exception = safe_stack((type(exc), exc, exc.__traceback__))
    logging.getLogger('neopm.runtime').log(getattr(logging, level, logging.INFO), message if message is not None else event_code,
        extra={'ops_event': event_code, 'ops_context': context, 'ops_metadata': metadata,
               'ops_exception': exception, 'ops_message': message is not None}, stacklevel=2)
