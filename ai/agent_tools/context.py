"""当前工具运行的可信上下文及会话作用域校验，不向模型暴露身份参数。"""
import json
from dataclasses import dataclass
from typing import Callable

from django.utils import timezone

from ..errors import AIError
from ..models import AgentConversation
from ..security import encrypt


@dataclass
class ToolContext:
    conversation: AgentConversation
    user: object
    tenant_id: object
    document: dict
    request_id: object
    check: Callable[[], None]

    def persist(self):
        """工具产生任务后立即登记，模型后续失败也能在页面找到任务。"""
        if not AgentConversation.objects.filter(pk=self.conversation.pk, run_id=self.request_id).update(
                encrypted_document=encrypt(json.dumps(self.document, ensure_ascii=False)), updated_at=timezone.now()):
            raise AIError('agent_run_expired', '本次对话运行已过期，请刷新后查看。', 409)

    def registered(self, kind, object_id):
        if str(object_id) not in self.document[kind]:
            raise AIError('agent_object_unavailable', '资料未关联到当前对话或无权访问。', 404)

    def attachment(self, attachment_id):
        item = self.document['attachments'].get(attachment_id)
        if item is None:
            raise AIError('attachment_unavailable', '附件未关联到当前对话。', 404)
        return item
