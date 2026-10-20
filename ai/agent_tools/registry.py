"""统一注册模块工具，并集中处理权限复核、错误和执行记录。"""
from functools import wraps

from .attachments import AttachmentTools
from .contracts import ContractTools
from .logging import ToolCallLog, tool_error
from .tasks import TaskTools
from .knowledge import KnowledgeTools

# 新业务模块在此显式登记；没有登记的方法不会暴露给模型。
TOOL_MODULES = (AttachmentTools, ContractTools, TaskTools, KnowledgeTools)


def wrap_tool(context, function, label):
    @wraps(function)
    def execute(*args, **kwargs):
        call = ToolCallLog(context, function, label, args, kwargs)
        with call.scope():
            call.start()
            stage, failure, event = 'check', None, None
            try:
                context.check()
                stage = 'invoke'
                try:
                    answer = function(*args, **kwargs)
                except Exception as error:
                    failure = error
                    code, message = tool_error(error)
                    answer = {'error': code, 'message': message}
                call.collect_result(answer)
                event = call.event(failure)
                context.document['events'].append(event)
                stage = 'persist'
                context.persist()
            except Exception as error:
                # 权限检查和即时持久化失败必须终止本轮；不能记录成工具成功。
                if event is not None:
                    event.update(call.event(error, stage))
                call.finish(error, stage)
                raise
            call.finish(failure)
            return answer
    return execute


def build_tools(context):
    """每轮创建绑定当前身份和会话的工具；保留函数签名供 Agno 生成参数结构。"""
    functions, names = [], set()
    for module_type in TOOL_MODULES:
        module = module_type(context)
        for name, label in module.labels:
            if name in names:
                raise ValueError('Duplicate agent tool: ' + name)
            names.add(name)
            functions.append(wrap_tool(context, getattr(module, name), label))
    return functions
