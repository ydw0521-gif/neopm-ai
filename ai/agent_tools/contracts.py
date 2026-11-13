"""合同工具：提交合同信息提取任务。"""
import hashlib

from ..models import ScenarioSetting
from ..services import create_task


class ContractTools:
    labels = (('analyze_contract', '分析合同'),)

    def __init__(self, context):
        self.context = context

    def analyze_contract(self, attachment_id: str) -> dict:
        """将当前对话的一份合同附件提交完整合同填单分析，返回异步任务编号。"""
        item = self.context.attachment(attachment_id)
        key = hashlib.sha256(f'{self.context.conversation.pk}:{self.context.request_id}:{attachment_id}'.encode()).hexdigest()
        values = {'scenario': 'contract_autofill', 'text': item['text'], 'idempotency_key': 'agent-' + key}
        # 合同分析沿用该场景已有模型绑定；未绑定才使用当前对话模型。
        if not ScenarioSetting.objects.filter(tenant_id=self.context.tenant_id, scenario='contract_autofill').exists():
            values['configuration_id'] = self.context.conversation.configuration_id
        task, _ = create_task(self.context.user, self.context.tenant_id, values)
        task_id = str(task.pk)
        if task_id not in self.context.document['tasks']:
            self.context.document['tasks'].append(task_id)
        self.context.persist()
        return {'task_id': task_id, 'status': task.status,
                'notice': '已提交合同分析。若仍在处理，告诉用户稍后刷新进度，不循环轮询。'}

