"""工具调用的关联日志；只记录可信编号和状态，不记录参数或资料正文。"""
import inspect
import time
import uuid

from django.db import DatabaseError
from ops.events import CONTEXT, emit, log_context, uuid_value
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from ..errors import AIError
from ..models import ContractDraft


def tool_error(error):
    if isinstance(error, AIError):
        return error.code, error.message
    if isinstance(error, PermissionDenied):
        return 'permission_denied', '当前账号无权执行此工具。'
    if isinstance(error, ValidationError):
        return 'invalid_input', '工具输入不符合要求，请核对后重试。'
    return 'tool_failed', '工具执行失败，请检查输入或查看任务。'


class ToolCallLog:
    def __init__(self, context, function, label, args, kwargs):
        self.context, self.function, self.label = context, function, label
        self.id = str(uuid.uuid4())
        self.started_at = time.monotonic()
        self.started_time = None
        self.task_id = self.draft_id = self.attachment_id = self.task_status = None
        self.previous_tasks = set(context.document['tasks'])
        self.previous_drafts = set(context.document['drafts'])
        try:
            arguments = inspect.signature(function).bind_partial(*args, **kwargs).arguments
        except TypeError:
            arguments = {}
        self.references(arguments)

    def references(self, values):
        if not isinstance(values, dict):
            return
        for field, kind in (('task_id', 'tasks'), ('draft_id', 'drafts'), ('attachment_id', 'attachments')):
            candidate = uuid_value(values.get(field))
            if candidate and candidate in self.context.document[kind]:
                setattr(self, field, candidate)
        # 读取/修改草稿时也能按原分析任务追踪，不能仅靠模型给出的 ID 关联任意对象。
        if self.draft_id and not self.task_id:
            try:
                task_id = ContractDraft.objects.filter(pk=self.draft_id, tenant_id=self.context.tenant_id,
                    owner_id=self.context.user.pk).values_list('task_id', flat=True).first()
            except DatabaseError:
                # 日志关联的额外查询失败不能代替业务工具的真实执行结果。
                task_id = None
            if task_id and str(task_id) in self.context.document['tasks']:
                self.task_id = str(task_id)

    def collect_result(self, result=None):
        values = dict(result) if isinstance(result, dict) else {}
        # 草稿预览使用 id；只有已经登记到当前会话的草稿才可关联。
        if uuid_value(values.get('id')) in self.context.document['drafts']:
            values['draft_id'] = values['id']
        for field, kind, previous in (('task_id', 'tasks', self.previous_tasks),
                                       ('draft_id', 'drafts', self.previous_drafts)):
            added = set(self.context.document[kind]) - previous
            if len(added) == 1:
                values.setdefault(field, next(iter(added)))
        self.references(values)
        if self.task_id and isinstance(result, dict) and result.get('status') in (
                'pending', 'running', 'cancelling', 'succeeded', 'failed', 'cancelled', 'timed_out'):
            self.task_status = result.get('status')

    def scope(self):
        return log_context(tenant_id=self.context.tenant_id, actor_id=self.context.user.pk,
            request_id=CONTEXT.get().get('request_id') or str(self.context.request_id),
            task_id=self.task_id, conversation_id=str(self.context.conversation.pk),
            agent_run_id=str(self.context.request_id), tool_call_id=self.id,
            tool_name=self.function.__name__, tool_module=self.function.__module__.rsplit('.', 1)[-1])

    def fields(self):
        return {'conversation_id': str(self.context.conversation.pk), 'agent_run_id': str(self.context.request_id),
            'tool_call_id': self.id, 'tool_name': self.function.__name__,
            'tool_module': self.function.__module__.rsplit('.', 1)[-1], 'task_id': self.task_id,
            'draft_id': self.draft_id, 'attachment_id': self.attachment_id,
            'duration_ms': max(0, int((time.monotonic() - self.started_at) * 1000))}

    def start(self):
        from django.utils import timezone
        self.started_time = timezone.now().isoformat()
        emit('agent.tool.started', message=f'开始调用工具：{self.label}（{self.function.__name__}）',
             status='running', **self.fields())

    def event(self, error=None, stage='invoke'):
        fields = self.fields()
        event = {'name': self.function.__name__, 'label': self.label,
            'status': 'failed' if error else 'succeeded', 'started_at': self.started_time, 'stage': stage,
            **{key: value for key, value in fields.items() if value is not None}}
        if error:
            event['error_code'], event['message'] = tool_error(error)
        return event

    def finish(self, error=None, stage='invoke'):
        # 即使工具在创建任务之后失败，也关联即时登记的任务，保留其真实状态。
        self.collect_result()
        fields = self.fields()
        fields.update(stage=stage, status='failed' if error else 'succeeded')
        if self.task_status:
            fields['task_status'] = self.task_status
        level = 'INFO'
        if error:
            fields['error_code'] = tool_error(error)[0]
            status = error.status if isinstance(error, AIError) else error.status_code if isinstance(error, APIException) else 500
            level = 'ERROR' if status >= 500 else 'WARNING'
        emit('agent.tool.failed' if error else 'agent.tool.succeeded',
             message=f'工具调用{"失败" if error else "成功"}：{self.label}（{self.function.__name__}）',
             level=level, exc=error, **fields)
