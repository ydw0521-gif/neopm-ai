"""按原合同主从结构实现的本地模拟适配器；没有原系统连接。"""
import hashlib
import json
import unicodedata
import uuid
from datetime import date, datetime, time
from pathlib import Path
from decimal import Decimal

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone
from ops.events import emit, log_context

from ai.conf import option
from ai.errors import AIError
from ai.identity import tenant_for
from ai.models import AgentConversation, AnalysisTask, ModelConfiguration, SimulationContract, SimulationReference, SimulationTerm
from ai.scenarios import validate_output
from ai.security import decrypt, encrypt
from .prefill import CENT, normalize_terms, validate_edits
from .schema import FIELDS

VERSION = 'local-contract-simulation-v1'
REQUIRED = ('name', 'project_id', 'contract_category_id', 'object_type', 'contract_nature', 'receive_or_pay',
            'amount', 'amount_basis', 'including_tax_amount', 'excluding_tax_amount', 'tax_amount')


def guard():
    if (not getattr(settings, 'LOCAL_MODE', False) or connection.vendor not in ('sqlite', 'postgresql')
            or str(option('CONTRACT_SIMULATION', 'false')).lower() not in ('true', '1', 'yes')):
        raise AIError('simulation_disabled', '合同模拟仅允许在显式启用的本地独立 SQLite 或 PostgreSQL 环境使用。', 503)


def encoded(value):
    return encrypt(json.dumps(value, ensure_ascii=False, sort_keys=True))


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def folded(value):
    return ''.join(unicodedata.normalize('NFKC', str(value)).split()).casefold()


def reference_kind(field):
    kind = FIELDS[field]['master']
    return 'company' if kind == 'company_fi' else kind


def seed(user, tenant_id):
    guard()
    tenant_for(user, str(tenant_id))
    rows = [('company', '演示集团（模拟）', {}), ('department', '演示工程部（模拟）', {}),
            ('project', '演示道路项目（模拟）', {}), ('client', '演示建设公司（模拟）', {}),
            ('vendor', '演示施工公司（模拟）', {}), ('contract_category', '演示施工合同（模拟）', {'object_type': 'YZHT'}),
            ('currency', '人民币', {}), ('bank', '演示银行（模拟）', {})]
    rows += [('tax_rate', str(rate) + '%', {'percentage': str(rate)}) for rate in (0, 6, 9, 13)]
    result = {}
    with transaction.atomic():
        for kind, name, metadata in rows:
            row, _ = SimulationReference.objects.get_or_create(tenant_id=tenant_id, owner_id=user.pk,
                kind=kind, name=name, defaults={'metadata': metadata})
            result.setdefault(kind, row)
        project = result['project']
        if not project.metadata:
            project.metadata = {field: result[kind].pk for field, kind in (
                ('company_id', 'company'), ('company_fi_id', 'company'), ('department_id', 'department'))}
            project.save(update_fields=['metadata', 'updated_at'])
    return result


def create_demo(user, tenant_id):
    """固定演示识别结果，不调用模型、不自动保存；由用户在卡片确认。"""
    references = seed(user, tenant_id)
    configuration = ModelConfiguration.objects.filter(tenant_id=tenant_id, is_enabled=True, protocol='chat_completions').exclude(encrypted_api_key='').first()
    if configuration is None:
        return False
    source = (Path(settings.BASE_DIR) / 'samples' / '合同模拟示例.txt').read_text(encoding='utf-8')
    def evidence(value):
        return {'raw': value, 'source_id': 'simulation:demo', 'quote': value, 'alternatives': []}
    fields = {'name': '演示道路施工合同', 'contract_number': 'DEMO-2026-001',
        'project_name': references['project'].name, 'company_name': references['company'].name,
        'company_fi_name': references['company'].name, 'department_name': references['department'].name,
        'contract_category_name': references['contract_category'].name, 'contract_nature': '原始合同',
        'object_type': '业主合同', 'receive_or_pay': '收款', 'party_a': references['client'].name,
        'party_b': references['vendor'].name, 'currency': '人民币', 'amount': '109万元', 'amount_basis': '含税',
        'tax_rate': '9%', 'signed_date': '2026年10月16日'}
    terms = [{'name': evidence('预付款'), 'condition': evidence('合同签订并收到合法发票后支付30%'),
              'ratio': evidence('30%'), 'amount': evidence('32.7万元')},
             {'name': evidence('竣工款'), 'condition': evidence('竣工验收合格并收到合法发票后支付70%'),
              'ratio': evidence('70%'), 'amount': evidence('76.3万元')}]
    result = validate_output('contract_autofill', json.dumps({'fields': {key: evidence(value) for key, value in fields.items()},
        'terms': terms, 'tax_rates': [], 'warnings': []}, ensure_ascii=False), [{'id': 'simulation:demo', 'text': source}])
    with transaction.atomic():
        task, _ = AnalysisTask.objects.get_or_create(tenant_id=tenant_id, owner_id=user.pk,
            scenario='contract_autofill', idempotency_key='local-contract-simulation-demo-v1', defaults={
                'scenario_version': 1, 'configuration': configuration, 'configuration_snapshot': configuration.snapshot(),
                'status': 'succeeded', 'stage': 'finished', 'finished_at': timezone.now(), 'result': result,
                'input_hash': digest(source), 'encrypted_input': encoded({'sources': [{'id': 'simulation:demo', 'text': source}]}),
                'sources': [{'id': 'simulation:demo', 'name': '内置合同模拟示例'}]})
        from . import services
        draft, _ = services.create(user, tenant_id, {'task_id': str(task.pk), 'project_id': references['project'].pk})
        document = {'messages': [{'id': str(uuid.uuid4()), 'role': 'assistant', 'error': None,
            'content': '这是内置合同模拟样例。识别结果由固定演示资料预置，本次没有调用模型。请核对下方草稿后点击“核对并模拟保存”，查看主表与付款条款的保存结果。'}],
            'attachments': {}, 'tasks': [str(task.pk)], 'drafts': [str(draft.pk)], 'requests': {}, 'events': []}
        AgentConversation.objects.get_or_create(pk=uuid.uuid5(uuid.NAMESPACE_URL, f'neopm-contract-simulation-demo:{tenant_id}:{user.pk}'),
            defaults={'tenant_id': tenant_id, 'owner_id': user.pk, 'configuration': configuration,
                      'title': '合同模拟保存演示', 'encrypted_document': encoded(document)})
    return True


class SimulationBackend:
    def authorize(self, user, tenant_id):
        guard()
        user.refresh_from_db()
        tenant_for(user, str(tenant_id))

    def rows(self, user, tenant_id, kind):
        return SimulationReference.objects.filter(tenant_id=tenant_id, owner_id=user.pk, kind=kind, is_active=True)

    def describe(self, user, tenant_id, target, project_id):
        self.authorize(user, tenant_id)
        if target != 'contract' or not self.rows(user, tenant_id, 'project').exists():
            raise AIError('simulation_access_denied', '当前账号没有模拟合同应用权限，请初始化本地演示资料。', 403)
        defaults = {'applicant_id': user.pk, 'application_date': timezone.localdate().isoformat()}
        if project_id is not None:
            project = self.rows(user, tenant_id, 'project').filter(pk=project_id).first()
            if project is None:
                raise AIError('simulation_access_denied', '无权访问模拟项目。', 403)
            defaults.update(project.metadata, project_id=project.pk)
        return {'connected': True, 'mode': 'simulation', 'schema_version': VERSION,
            'fields': {key: {'required': key in REQUIRED, 'writable': key not in ('applicant_id', 'application_date')}
                       for key in FIELDS}, 'defaults': defaults, 'initial_contract': True,
            'terms_required': True, 'list_missing_candidates': True}

    def candidates(self, user, tenant_id, target, field, text, selected_id, context):
        self.authorize(user, tenant_id)
        if field == 'applicant_id':
            return [{'id': user.pk, 'label': user.get_username(), 'match': 'similar'}] if selected_id in (None, user.pk) else []
        if field == 'parent_contract_id':
            rows = SimulationContract.objects.filter(tenant_id=tenant_id, owner_id=user.pk)
            if selected_id is not None:
                rows = rows.filter(pk=selected_id)
            return [{'id': row.pk, 'label': row.number, 'match': 'exact' if folded(text) == folded(row.number) else 'similar'}
                    for row in rows.order_by('pk')[:21]]
        rows = self.rows(user, tenant_id, reference_kind(field))
        if selected_id is not None:
            rows = rows.filter(pk=selected_id)
        return [{'id': row.pk, 'label': row.name, 'match': 'exact' if folded(text) == folded(row.name) else 'similar',
                 **({'percentage': row.metadata['percentage']} if 'percentage' in row.metadata else {})}
                for row in rows.order_by('pk')[:21]]

    def validate(self, user, tenant_id, target, values, terms, context):
        self.authorize(user, tenant_id)
        issues = []
        def issue(field, code, message):
            issues.append({'field': field, 'code': code, 'message': message, 'blocking': True})
        for field in REQUIRED:
            if values.get(field) is None:
                issue(field, 'simulation_required', FIELDS[field]['label'] + '不能为空。')
        if not values.get('client_id') and not values.get('vendor_id'):
            issue('client_id', 'partner_required', '合同甲方或乙方至少需要选择一方。')
        for field, value in values.items():
            if FIELDS[field]['type'] == 'reference' and value is not None:
                if not self.candidates(user, tenant_id, target, field, '', value, context):
                    issue(field, 'simulation_reference_denied', FIELDS[field]['label'] + '不存在、已停用或无权使用。')
        if values.get('applicant_id') != user.pk:
            issue('applicant_id', 'simulation_identity_mismatch', '申请人必须为当前用户。')
        project = self.rows(user, tenant_id, 'project').filter(pk=values.get('project_id')).first()
        if project:
            for field, expected in project.metadata.items():
                if values.get(field) is not None and values[field] != expected:
                    issue(field, 'simulation_project_mismatch', FIELDS[field]['label'] + '与所选项目不一致。')
        category = self.rows(user, tenant_id, 'contract_category').filter(pk=values.get('contract_category_id')).first()
        if category and category.metadata.get('object_type') != values.get('object_type'):
            issue('object_type', 'simulation_category_mismatch', '合同大类与模拟合同类型配置不一致。')
        parent_id = values.get('parent_contract_id')
        if values.get('contract_nature') == '2':
            if not parent_id or not SimulationContract.objects.filter(pk=parent_id, tenant_id=tenant_id,
                    owner_id=user.pk, project_id=values.get('project_id')).exists():
                issue('parent_contract_id', 'simulation_parent_required', '补充合同必须关联当前项目中有权限的模拟原合同。')
        if len(values.get('name') or '') > 200:
            issue('name', 'simulation_field_length', '合同名称最多200个字符。')
        if len(values.get('contract_number') or '') > 100:
            issue('contract_number', 'simulation_field_length', '文件合同编号最多100个字符。')
        for field in ('client_bank_account', 'vendor_bank_account', 'vendor_bank_account_name'):
            if len(values.get(field) or '') > (200 if field.endswith('_name') else 100):
                issue(field, 'simulation_field_length', FIELDS[field]['label'] + '超出业务字段长度。')
        gross, net, tax = (values.get(key) for key in ('including_tax_amount', 'excluding_tax_amount', 'tax_amount'))
        if all(value is not None for value in (gross, net, tax)) and abs(Decimal(gross) - Decimal(net) - Decimal(tax)) > CENT:
            issue('tax_amount', 'simulation_amount_mismatch', '含税金额应等于不含税金额与税额之和。')
        if values.get('amount_basis') and values.get('amount') is not None:
            selected = gross if values['amount_basis'] == 'gross' else net
            if selected is not None and abs(Decimal(values['amount']) - Decimal(selected)) > CENT:
                issue('amount', 'simulation_amount_mismatch', '签订金额与金额口径不一致。')
        rate = self.rows(user, tenant_id, 'tax_rate').filter(pk=values.get('tax_rate_id')).first()
        percentage = rate.metadata.get('percentage') if rate else values.get('tax_rate_percent')
        if rate and values.get('tax_rate_percent') is not None and Decimal(values['tax_rate_percent']) != Decimal(percentage):
            issue('tax_rate_id', 'simulation_tax_mismatch', '业务税率与税率数值不一致。')
        if percentage is not None and gross is not None and net is not None:
            expected = (Decimal(gross) / (1 + Decimal(percentage) / 100)).quantize(CENT)
            if abs(Decimal(net) - expected) > CENT:
                issue('excluding_tax_amount', 'simulation_tax_mismatch', '金额与所选税率不一致。')
        if values.get('contract_nature') == '1':
            for after, before in (('total_amount', 'including_tax_amount'),
                                  ('total_amount_without_tax', 'excluding_tax_amount'), ('total_amount_tax', 'tax_amount')):
                if values.get(after) is not None and values.get(before) is not None and abs(Decimal(values[after]) - Decimal(values[before])) > CENT:
                    issue(after, 'simulation_initial_amount', '原始合同的变更后金额应与初始金额一致。')
        if not terms:
            issue('terms', 'simulation_terms_required', '请至少保留一个付款节点。')
        for index, row in enumerate(terms):
            if not row.get('condition') or len(row.get('condition') or '') > 500 or len(row.get('name') or '') > 200:
                issue(f'terms.{index}', 'simulation_term_invalid', '条款条件必填且最多500字，名称最多200字。')
            if row.get('start_date') and row.get('end_date') and row['start_date'] > row['end_date']:
                issue(f'terms.{index}', 'simulation_term_invalid', '条款结束日期不能早于开始日期。')
        return issues

    def save(self, user, tenant_id, target, values, terms, context, idempotency_key):
        self.authorize(user, tenant_id)
        if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 100:
            raise AIError('invalid_idempotency_key', '模拟保存幂等键无效。')
        values, terms = validate_edits(values), normalize_terms(terms)
        payload = {'values': values, 'terms': terms}
        with log_context(tenant_id=tenant_id, actor_id=user.pk):
            emit('contract.simulation.started', message='开始模拟合同保存', status='running')
            try:
                with transaction.atomic():
                    current = self.describe(user, tenant_id, target, values.get('project_id'))
                    issues = self.validate(user, tenant_id, target, values, terms, current)
                    if issues:
                        raise AIError('simulation_validation_failed', issues[0]['message'], 409)
                    record, created = SimulationContract.objects.get_or_create(tenant_id=tenant_id,
                        idempotency_key=idempotency_key, defaults={'owner_id': user.pk,
                        'project_id': values['project_id'], 'payload_hash': digest(payload), 'encrypted_document': encoded(payload)})
                    if record.owner_id != user.pk or record.payload_hash != digest(payload):
                        raise AIError('idempotency_conflict', '模拟保存幂等键与原提交不一致。', 409)
                    if created:
                        record.number = 'SIM-HT-' + timezone.localdate().strftime('%Y%m%d') + f'-{record.pk:06d}'
                        mapped = {key: value for key, value in values.items() if key not in ('amount_basis', 'tax_rate_percent')}
                        mapped.update(number=record.number, status='0', contract_status='0',
                            tenant_id=tenant_id, create_user_id=user.pk, write_user_id=user.pk, applicant_id=user.pk,
                            is_including_tax='1' if values['amount_basis'] == 'gross' else '0')
                        record.encrypted_document = encoded({**payload, 'mapped_master': mapped})
                        record.save(update_fields=['number', 'encrypted_document', 'updated_at'])
                        emit('contract.simulation.master', message='模拟合同主表已写入，等待条款及事务提交', status='running')
                        for index, row in enumerate(terms, 1):
                            mapped_term = {'contract_id': record.pk, 'project_id': values['project_id'],
                                'company_id': values.get('company_id'), 'department_id': values.get('department_id'),
                                'tenant_id': tenant_id, 'create_user_id': user.pk, 'write_user_id': user.pk,
                                'applicant_id': user.pk, 'sequence': index, 'seq': index, 'name': row.get('name'),
                                'description': row['condition'], 'pay_rate': row.get('ratio'), 'amount': row.get('amount'),
                                'start_date': timezone.make_aware(datetime.combine(date.fromisoformat(row['start_date']), time.min)).isoformat() if row.get('start_date') else None,
                                'end_date': timezone.make_aware(datetime.combine(date.fromisoformat(row['end_date']), time.min)).isoformat() if row.get('end_date') else None}
                            SimulationTerm.objects.create(contract=record, sequence=index,
                                encrypted_document=encoded({'semantic': row, 'mapped_term': mapped_term}))
                        emit('contract.simulation.terms', message='模拟合同条款已写入，等待事务提交', status='running', recognized_count=len(terms))
            except Exception as error:
                emit('contract.simulation.failed', message='模拟合同保存失败，本次主从写入已回滚', level='ERROR', exc=error,
                     status='failed', error_code=error.code if isinstance(error, AIError) else 'simulation_save_failed')
                raise
            emit('contract.simulation.succeeded', message='模拟合同主从保存成功' if created else '模拟合同重复确认，复用已有单据',
                 status='succeeded', recognized_count=len(terms))
            return {'id': record.pk, 'number': record.number, 'object_type': 'contract', 'simulation': True}


def receipt(user, tenant_id, record_id):
    adapter = SimulationBackend()
    adapter.authorize(user, tenant_id)
    record = SimulationContract.objects.filter(pk=record_id, tenant_id=tenant_id, owner_id=user.pk).first()
    if record is None:
        raise AIError('simulation_record_unavailable', '模拟单据不存在或无权查看。', 404)
    adapter.describe(user, tenant_id, 'contract', record.project_id)
    document = json.loads(decrypt(record.encrypted_document))
    return {'id': record.pk, 'number': record.number, 'simulation': True, 'business_saved': False,
        'status': record.status, 'status_label': '待提交', 'values': document['values'],
        'terms': [json.loads(decrypt(row.encrypted_document))['semantic'] for row in record.terms.order_by('sequence')],
        'notice': '本单仅保存到独立 AI 模拟表，未创建原系统合同，也未提交审批。'}
