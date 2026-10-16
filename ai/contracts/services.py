import hashlib
import json
import logging

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from ops.events import update_context

from ai.errors import AIError
from ai.models import AnalysisTask, ContractDraft
from ai.security import decrypt, encrypt
from ai.services import get_task
from .business import backend, describe
from .prefill import build, normalize_terms, validate_edits
from .schema import FIELDS

logger = logging.getLogger(__name__)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def encoded(document):
    return encrypt(json.dumps(document, ensure_ascii=False))


def get(user, tenant_id, draft_id):
    draft = ContractDraft.objects.filter(pk=draft_id, tenant_id=tenant_id, owner_id=user.pk).first()
    if draft is None:
        raise AIError('draft_unavailable', '合同草稿不存在或无权访问。', 404)
    get_task(user, tenant_id, draft.task_id)
    update_context(task_id=draft.task_id)
    return draft


def preview(draft, user, tenant_id):
    adapter = backend()
    document = json.loads(decrypt(draft.encrypted_document)) if draft.encrypted_document else {}
    submitted = document.get('submission')
    effective_project = (submitted['values'].get('project_id') if submitted else
                         draft.business_record.get('project_id', document.get('edits', {}).get('project_id', draft.project_id)))
    context = describe(adapter, user, tenant_id, draft.target, effective_project)
    simulation = bool(draft.business_record.get('simulation') if draft.status == 'saved' else context.get('mode') == 'simulation')
    if not draft.encrypted_document:
        if draft.status == 'saved':
            return ({'id': str(draft.pk), 'task_id': str(draft.task_id), 'revision': draft.revision,
                     'status': 'saved', 'business_saved': not simulation, 'simulation': simulation,
                     'simulation_saved': simulation, 'business_record': draft.business_record,
                     'content_expired': True, 'can_save': False,
                     'notice': '草稿内容已按保留期限清理，业务保存关联继续保留以防重复建单。'}, adapter, context, {})
        raise AIError('draft_expired', '合同草稿内容已过期。', 410)
    rendering_context = context
    rendering_document = document
    if draft.status == 'saved' and submitted:
        # 展示当时保存的内容，避免以后默认值或计算规则改变后显示成另一份单据。
        rendering_document = document | {'edits': submitted['values'], 'terms': submitted['terms'], 'terms_edited': True}
        rendering_context = context | {'fields': {key: value | {'writable': True} for key, value in context['fields'].items()}}
    result = build(rendering_document, rendering_context, adapter, user, tenant_id, draft.target)
    if draft.status == 'saved':
        for key, state in result['fields'].items():
            state['writable'] = context['fields'].get(key, {}).get('writable', True)
    result['preview_hash'] = digest({key: result[key] for key in ('fields', 'values', 'terms', 'issues', 'schema_version')})
    result.update(id=str(draft.pk), task_id=str(draft.task_id), target=draft.target,
                  project_id=draft.project_id, revision=draft.revision, status=draft.status,
                  business_record=draft.business_record, business_saved=draft.status == 'saved' and not simulation,
                  simulation=simulation, simulation_saved=draft.status == 'saved' and simulation,
                  sources=draft.task.sources, term_evidence=document['extraction'].get('terms', []))
    if draft.status != 'draft':
        result['can_save'] = False
    if simulation:
        result.update(business_connected=False, simulation_connected=context.get('connected') is True)
        result['notice'] = '本地模拟保存：仅写入独立 AI 模拟表，未创建原系统合同，也未提交审批。'
    return result, adapter, context, document


def create(user, tenant_id, data):
    task = get_task(user, tenant_id, data['task_id'])
    update_context(task_id=task.pk)
    if task.scenario != 'contract_autofill' or task.status != AnalysisTask.SUCCEEDED:
        raise AIError('contract_result_required', '请先完成上传合同自动填单分析。', 409)
    target, project_id = data.get('target', 'contract'), data.get('project_id')
    # 即使重复提交，也复核目标应用/项目权限。
    describe(backend(), user, tenant_id, target, project_id)
    with transaction.atomic():
        try:
            with transaction.atomic():
                draft = ContractDraft.objects.create(task=task, tenant_id=tenant_id, owner_id=user.pk,
                    target=target, project_id=project_id,
                    encrypted_document=encoded({'extraction': task.result, 'edits': {}, 'terms_edited': False}))
                created = True
        except IntegrityError:
            draft = get(user, tenant_id, ContractDraft.objects.get(task=task).pk)
            if draft.target != target or draft.project_id != project_id:
                raise AIError('draft_target_conflict', '该任务已关联另一草稿目标，请新建分析任务。', 409) from None
            created = False
    logger.info('合同填单草稿已受理', extra={'fields': {'task_id': str(task.pk), 'draft_id': str(draft.pk), 'created': created}})
    return draft, created


def update(draft, user, tenant_id, data):
    if draft.status != 'draft':
        raise AIError('draft_locked', '草稿已提交保存，不能继续修改；保存结果待确认时请使用同一确认请求重试。', 409)
    if draft.revision != data['revision']:
        raise AIError('draft_version_conflict', '草稿已更新，请重新读取后修改。', 409)
    _, _, context, document = preview(draft, user, tenant_id)
    changes = validate_edits(data.get('values', {}))
    for key in changes:
        if not context['fields'].get(key, {}).get('writable', True):
            raise AIError('read_only_field', FIELDS[key]['label'] + '由业务系统控制，不能修改。')
    for key in data.get('reset_fields', []):
        document['edits'].pop(key, None)
    document['edits'].update(changes)
    if 'terms' in data:
        document.update(terms=normalize_terms(data['terms']), terms_edited=True)
    if data.get('reset_terms'):
        document.pop('terms', None)
        document['terms_edited'] = False
    # 条件更新也防护 SQLite（select_for_update 不生效）及读取后并发修改。
    updated = ContractDraft.objects.filter(pk=draft.pk, revision=data['revision'], status='draft').update(
        encrypted_document=encoded(document), revision=F('revision') + 1, updated_at=timezone.now())
    if not updated:
        raise AIError('draft_version_conflict', '草稿已更新，请重新读取后修改。', 409)
    draft.refresh_from_db()
    logger.info('合同填单草稿已修改', extra={'fields': {'draft_id': str(draft.pk), 'revision': draft.revision}})
    return draft


def confirm(draft, user, tenant_id, data):
    result, adapter, context, document = preview(draft, user, tenant_id)
    if draft.status == 'saved':
        return draft
    if data.get('confirm') is not True:
        raise AIError('confirmation_required', '请核对整单内容后确认保存。')
    if context.get('connected') is not True:
        raise AIError('business_connector_unavailable', '尚未接入原业务保存接口，草稿可编辑但不能创建合同单据。', 503)
    allowed_hashes = {result['preview_hash']}
    if draft.status == 'submitting' and document.get('submission_preview_hash'):
        allowed_hashes.add(document['submission_preview_hash'])
    if draft.revision != data['revision'] or data['preview_hash'] not in allowed_hashes:
        raise AIError('draft_version_conflict', '草稿、表单配置或基础资料已变化，请重新读取并核对。', 409)
    if any(item['blocking'] for item in result['issues']):
        raise AIError('draft_incomplete', '存在必填、冲突或待核对项，请先完善草稿。', 409)
    payload = {'values': result['values'], 'terms': result['terms'], 'schema_version': result['schema_version']}
    if draft.status == 'draft':
        document['submission'] = payload
        document['submission_preview_hash'] = data['preview_hash']
        # 先落库保存固定的提交内容，远端超时后也不能改变内容或幂等键。
        updated = ContractDraft.objects.filter(pk=draft.pk, revision=data['revision'], status='draft').update(
            status='submitting', encrypted_document=encoded(document), updated_at=timezone.now())
        if not updated:
            raise AIError('draft_version_conflict', '草稿已变化，请重新读取后确认。', 409)
    elif digest(document.get('submission')) != digest(payload):
        raise AIError('submission_changed', '待确认的保存内容与当前业务资料不同，请联系管理员核对原保存结果。', 409)
    try:
        # 适配器必须在原系统内再次鉴权/校验，并原子、持久幂等保存主从单据。
        record = adapter.save(user, tenant_id, draft.target, payload['values'], payload['terms'], context,
                              'contract-draft:' + str(draft.pk))
        if (not isinstance(record, dict) or not isinstance(record.get('id'), (str, int))
                or isinstance(record.get('id'), bool) or not str(record['id']).strip()
                or len(str(record['id'])) > 100 or record.get('object_type') != 'contract'):
            raise ValueError()
        safe_record = {'id': str(record['id']), 'object_type': 'contract'}
        if context.get('mode') == 'simulation':
            if record.get('simulation') is not True or not isinstance(record.get('number'), str) or not record['number'].startswith('SIM-HT-'):
                raise ValueError()
            safe_record.update(simulation=True, number=record['number'][:80])
        if payload['values'].get('project_id') is not None:
            safe_record['project_id'] = payload['values']['project_id']
    except Exception:
        logger.warning('合同保存结果待核对，请用同一草稿重试', extra={'fields': {
            'draft_id': str(draft.pk), 'error_code': 'business_save_unconfirmed'}})
        # 不把远端原文或异常内容返回/写日志，结果未知也不允许改草稿重建单据。
        raise AIError('business_save_unconfirmed', '尚未确认业务保存结果，请用同一草稿重试；不要新建重复单据。', 503) from None
    ContractDraft.objects.filter(pk=draft.pk, status='submitting').update(
        status='saved', business_record=safe_record, updated_at=timezone.now())
    draft.refresh_from_db()
    logger.info('合同主从单据保存已确认', extra={'fields': {'draft_id': str(draft.pk), 'business_id': safe_record['id']}})
    return draft
