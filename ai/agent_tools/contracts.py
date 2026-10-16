"""合同工具：分析和草稿编辑，正式保存由用户确认接口负责。"""
import hashlib

from ..contracts import services as contracts
from ..contracts.views import EditSerializer
from ..models import ScenarioSetting
from ..services import create_task


class ContractTools:
    labels = (
        ('analyze_contract', '分析合同'),
        ('create_contract_draft', '生成合同草稿'),
        ('get_contract_draft', '读取合同草稿'),
        ('update_contract_draft', '更新合同草稿'),
        ('update_contract_terms', '更新付款条款'),
    )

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

    def create_contract_draft(self, task_id: str) -> dict:
        """将当前对话已完成的合同分析生成草稿，尚不创建原业务合同。"""
        self.context.registered('tasks', task_id)
        draft, _ = contracts.create(self.context.user, self.context.tenant_id, {'task_id': task_id})
        draft_id = str(draft.pk)
        if draft_id not in self.context.document['drafts']:
            self.context.document['drafts'].append(draft_id)
        self.context.persist()
        return self.get_contract_draft(draft_id)

    def get_contract_draft(self, draft_id: str) -> dict:
        """读取当前对话的合同草稿、中文字段、缺失项及真实保存状态。"""
        self.context.registered('drafts', draft_id)
        return contracts.preview(contracts.get(self.context.user, self.context.tenant_id, draft_id), self.context.user, self.context.tenant_id)[0]

    def update_contract_draft(self, draft_id: str, values: dict) -> dict:
        """按用户明确补充的信息修改草稿。values 的键沿用读取草稿时返回的字段键。"""
        self.context.registered('drafts', draft_id)
        draft = contracts.get(self.context.user, self.context.tenant_id, draft_id)
        serializer = EditSerializer(data={'revision': draft.revision, 'values': values})
        serializer.is_valid(raise_exception=True)
        contracts.update(draft, self.context.user, self.context.tenant_id, serializer.validated_data)
        return self.get_contract_draft(draft_id)

    def update_contract_terms(self, draft_id: str, terms: list[dict]) -> dict:
        """按用户明确补充的信息更新完整付款条款列表，尚不保存到原业务合同。"""
        self.context.registered('drafts', draft_id)
        draft = contracts.get(self.context.user, self.context.tenant_id, draft_id)
        serializer = EditSerializer(data={'revision': draft.revision, 'terms': terms})
        serializer.is_valid(raise_exception=True)
        contracts.update(draft, self.context.user, self.context.tenant_id, serializer.validated_data)
        return self.get_contract_draft(draft_id)

