import hashlib
import json
import time
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from ops.events import CONTEXT, emit, log_context, update_context
from ops.exchanges import capture_exchange
from . import provider
from .conf import enabled, integer
from .context import check_sources, collect
from .errors import AIError
from .identity import tenant_for
from .models import AnalysisTask, CallAttempt, ModelConfiguration, ScenarioSetting, AgentConversation, DefaultAnalysisModel
from .scenarios import SCENARIOS, messages, scenario, validate_output
from .security import decrypt, encrypt
from .system_access import client_lock, check_queue, check_model_slots, task_slots_available


def ensure_enabled():
    """统一拦截未启用部署中的 AI 调用。"""
    if not enabled():
        raise AIError('ai_disabled', 'AI 功能尚未启用。', 503)


def default_configuration_id(tenant_id):
    return DefaultAnalysisModel.objects.filter(tenant_id=tenant_id).values_list('configuration_id', flat=True).first()


def configuration_for(tenant_id, code, configuration_id=None, *, pinned=False):
    """新任务优先使用租户默认模型。已入队任务保留受理时的模型。"""
    setting = ScenarioSetting.objects.filter(tenant_id=tenant_id, scenario=code).first()
    if setting and not setting.is_enabled:
        raise AIError('scenario_disabled', '该 AI 场景已停用。')
    default_id = default_configuration_id(tenant_id)
    bound_id = setting.configuration_id if setting else None
    if default_id is None and bound_id and configuration_id and configuration_id != bound_id:
        raise AIError('invalid_configuration', '所选配置与场景配置不匹配。')
    if not pinned:
        configuration_id = default_id or bound_id or configuration_id
    if configuration_id is None:
        choices = ModelConfiguration.objects.filter(tenant_id=tenant_id, is_enabled=True,
            protocol='chat_completions').exclude(encrypted_api_key='').order_by('pk')
        ids = list(choices.values_list('pk', flat=True)[:2])
        if len(ids) != 1:
            raise AIError('configuration_required', '请管理员设置租户默认模型。', 503)
        configuration_id = ids[0]
    configuration = ModelConfiguration.objects.filter(tenant_id=tenant_id, pk=configuration_id).first()
    if not configuration or configuration.protocol != 'chat_completions' or not configuration.is_enabled or not configuration.encrypted_api_key:
        raise AIError('configuration_unavailable', '模型配置不存在、已停用或未配置密钥。', 503)
    return configuration


def enqueue(task_id, countdown=0):
    """提交 Celery 任务；队列不可用时记录失败，不泄露连接异常。"""
    from .tasks import execute_analysis
    task = AnalysisTask.objects.filter(pk=task_id).first()
    context = {'task_id': task_id, 'tenant_id': task.tenant_id if task else None, 'actor_id': task.owner_id if task else None}
    try:
        execute_analysis.apply_async(args=[str(task_id)], expires=3600, countdown=countdown,
                                     retry=False, ignore_result=True,
                                     headers={'request_id': CONTEXT.get().get('request_id') or str(uuid.uuid4())})
        emit('task.queued', **context)
    except Exception as error:
        emit('task.queue_failed', level='ERROR', exc=error, error_code='queue_unavailable', **context)
        # 队列异常可能包含连接配置，对外只保存固定错误信息。
        AnalysisTask.objects.filter(pk=task_id, status=AnalysisTask.PENDING).update(
            status=AnalysisTask.FAILED, stage='finished', error_code='queue_unavailable',
            error_message='AI 任务队列不可用，请恢复队列后重试。', finished_at=timezone.now())


def enqueue_in_context(task_id, context):
    """事务回调保留受理时的关联编号，不依赖回调执行时的请求上下文。"""
    with log_context(**context):
        enqueue(task_id)


def create_task(user, tenant_id, data, uploads=(), previous=None):
    """收集授权资料并加密保存，按幂等键创建任务，在事务提交后入队。"""
    emit('analysis.started', tenant_id=tenant_id, actor_id=user.pk, scenario=data['scenario'])
    ensure_enabled()
    definition = scenario(data['scenario'], tenant_id)
    if previous and previous.scenario_snapshot:
        definition = previous.scenario_snapshot
    scope = {'tenant_id': tenant_id, 'owner_id': user.pk, 'scenario': data['scenario'],
             'idempotency_key': data['idempotency_key']}
    # 满队列先拒绝新任务，避免继续解析上传文件。
    with client_lock(user) as identity:
        existing = AnalysisTask.objects.filter(**scope).first()
        if existing is None:
            check_queue(identity)
    configuration = existing.configuration if existing else configuration_for(
        tenant_id, data['scenario'], data.get('configuration_id'))
    collection_started = time.monotonic()
    emit('input.started', tenant_id=tenant_id, actor_id=user.pk, scenario=data['scenario'])
    if previous:
        authorize_task(previous, user, tenant_id)
        if not previous.encrypted_input:
            raise AIError('input_expired', '原输入已按保留期限清理，请重新提交资料。', 409)
        context = json.loads(decrypt(previous.encrypted_input))
    else:
        context = collect(user, tenant_id, data, uploads, definition)
    emit('input.completed', tenant_id=tenant_id, actor_id=user.pk, scenario=data['scenario'],
         source_count=len(context['sources']), file_count=len(uploads), context_chars=len(json.dumps(context['sources'], ensure_ascii=False)),
         duration_ms=int((time.monotonic() - collection_started) * 1000))
    parameters = {key: str(data[key]) for key in ('date_from', 'date_to') if data.get(key)}
    payload = {'scenario': data['scenario'], 'configuration': configuration.pk,
               'source_type': data.get('source_type', ''), 'source_id': data.get('source_id'),
               'parameters': parameters, 'sources': context['sources']}

    def input_digest(configuration_id):
        return hashlib.sha256(json.dumps({**payload, 'configuration': configuration_id},
            sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    with client_lock(user) as identity:
        try:
            with transaction.atomic():
                task = AnalysisTask.objects.filter(**scope).first()
                created = task is None
                if created:
                    check_queue(identity)
                    task = AnalysisTask.objects.create(**scope, scenario_version=definition['version'],
                        scenario_snapshot=definition if data['scenario'] not in SCENARIOS else {},
                        configuration=configuration, configuration_snapshot=configuration.snapshot(),
                        source_type=payload['source_type'], source_id=payload['source_id'], parameters=parameters,
                        encrypted_input=encrypt(json.dumps(context, ensure_ascii=False)), input_hash=input_digest(configuration.pk),
                        sources=[{key: value for key, value in source.items() if key != 'text'} for source in context['sources']],
                        retry_of=previous)
        except IntegrityError:
            task = AnalysisTask.objects.get(**scope)
            created = False
        if not created:
            # 默认模型变更后，未指定模型的重复提交仍返回已受理任务。
            compare_id = task.configuration_id
            if data.get('configuration_id') and default_configuration_id(tenant_id) is None:
                compare_id = data['configuration_id']
            if task.input_hash != input_digest(compare_id):
                raise AIError('idempotency_conflict', '同一幂等键不能用于不同输入。', 409)
            authorize_task(task, user, tenant_id)
        update_context(task_id=task.pk)
        emit('task.created' if created else 'task.reused', tenant_id=tenant_id, actor_id=user.pk,
             task_id=task.pk, scenario=task.scenario, configuration_id=task.configuration_id, status=task.status)
        if created:
            queue_context = dict(CONTEXT.get())
            transaction.on_commit(lambda: enqueue_in_context(task.pk, queue_context))
    return task, created


def authorize_task(task, user, tenant_id):
    """检查任务归属及当前资料权限，防止历史结果绕过权限收回。"""
    if task.tenant_id != tenant_id or task.owner_id != user.pk:
        raise AIError('task_unavailable', '任务不存在或无权访问。', 404)
    tenant_for(user, str(tenant_id))
    check_sources(task, user)


def get_task(user, tenant_id, task_id):
    """查询当前用户的任务，并复核其关联业务资料权限。"""
    task = AnalysisTask.objects.filter(tenant_id=tenant_id, owner_id=user.pk, pk=task_id).first()
    if task is None:
        raise AIError('task_unavailable', '任务不存在或无权访问。', 404)
    authorize_task(task, user, tenant_id)
    return task


def cancel_task(task):
    """取消排队任务，或将执行中的任务标记为等待取消。"""
    with transaction.atomic():
        task = AnalysisTask.objects.select_for_update().get(pk=task.pk)
        if task.status == AnalysisTask.PENDING:
            task.status, task.finished_at, task.stage = AnalysisTask.CANCELLED, timezone.now(), 'finished'
        elif task.status == AnalysisTask.RUNNING:
            task.status = AnalysisTask.CANCELLING
        task.save(update_fields=['status', 'finished_at', 'stage', 'updated_at'])
    emit('task.cancel_requested', tenant_id=task.tenant_id, actor_id=task.owner_id, task_id=task.pk, status=task.status)
    return task


def invoke(configuration_id, tenant_id, owner_id, prompt, task=None, purpose='analysis', tools=None, embeddings=False):
    """锁定系统与模型预留并发槽位，调用模型并统计用量，不限制累计消耗。"""
    ensure_enabled()
    owner = get_user_model().objects.get(pk=owner_id)
    access_scope = 'knowledge' if embeddings else 'agent' if purpose == 'agent' else 'analysis'
    with client_lock(owner, access_scope) as identity:
        check_model_slots(identity)
        configuration = ModelConfiguration.objects.select_for_update().get(pk=configuration_id, tenant_id=tenant_id)
        if task:
            current_task = AnalysisTask.objects.select_for_update().get(pk=task.pk)
            if current_task.status != AnalysisTask.RUNNING:
                raise AIError('task_cancelled', '任务已取消或终止。', 409)
        if not configuration.is_enabled or not configuration.encrypted_api_key:
            raise AIError('configuration_unavailable', '模型配置已停用或未配置密钥。', 503)
        if configuration.protocol != ('embeddings' if embeddings else 'chat_completions'):
            raise AIError('unsupported_protocol', '尚未支持此模型协议。', 400)
        provider.endpoint(configuration.base_url, resolve=False, tenant_id=tenant_id)
        api_key = decrypt(configuration.encrypted_api_key)  # 明文只在本次后端调用中使用。
        active = CallAttempt.objects.filter(configuration=configuration, status='running').count()
        if active >= configuration.max_concurrency:
            raise AIError('concurrency_limit', 'AI 并发调用已达上限，请稍后重试。', 429)
        call_started = timezone.now()
        deadline = call_started + timedelta(seconds=configuration.connect_timeout + configuration.response_timeout + 5)
        attempt = CallAttempt.objects.create(tenant_id=tenant_id, owner_id=owner_id, configuration=configuration,
            task=task, purpose=purpose, scenario=task.scenario if task else '',
            configuration_snapshot=configuration.snapshot(), deadline_at=deadline)
        configuration.calls_used += 1
        configuration.save(update_fields=['calls_used', 'updated_at'])
        if task:
            # 任务期限只可后延不可缩短：调用窗口若截断任务预算，模型返回后的校验阶段会被回收命令判超时并丢弃已付费结果。
            budget = (current_task.started_at or call_started) + timedelta(seconds=integer('TASK_TIMEOUT', 600))
            AnalysisTask.objects.filter(pk=task.pk, status=AnalysisTask.RUNNING).update(
                deadline_at=max(deadline, budget), configuration_snapshot=configuration.snapshot(), stage='model_call')
    started = time.monotonic()
    log_fields = {'tenant_id': tenant_id, 'actor_id': owner_id, 'task_id': task.pk if task else None,
                  'configuration_id': configuration_id, 'attempt_id': attempt.pk, 'model': configuration.model,
                  'scenario': task.scenario if task else purpose}
    log_fields.update({key: CONTEXT.get()[key] for key in ('knowledge_base_id', 'document_id', 'version_id') if CONTEXT.get().get(key)})
    emit('model.started', source='model', **log_fields)
    try:
        with log_context(tenant_id=tenant_id, actor_id=owner_id, task_id=task.pk if task else None, source='model', attempt_id=attempt.pk):
            content, usage = (provider.complete(configuration, api_key, prompt, tools=tools) if tools is not None
                              else provider.embed(configuration, api_key, prompt) if embeddings else provider.complete(configuration, api_key, prompt))
        CallAttempt.objects.filter(pk=attempt.pk, status='running').update(
            status='succeeded', finished_at=timezone.now(), duration_ms=int((time.monotonic() - started) * 1000), **usage)
        emit('model.succeeded', source='model', duration_ms=int((time.monotonic() - started) * 1000),
             **log_fields, **usage)
        return content
    except AIError as error:
        # 截断或空答案依然保留服务商给出的 Token 用量，不把已消耗记成未知。
        failed_usage = {key: value for key, value in error.usage.items()
                        if key in ('input_tokens', 'output_tokens') and (value is None or type(value) is int and value >= 0)}
        CallAttempt.objects.filter(pk=attempt.pk, status='running').update(
            status='unknown' if error.unknown else 'failed', error_code=error.code,
            finished_at=timezone.now(), duration_ms=int((time.monotonic() - started) * 1000), **failed_usage)
        emit('model.failed', source='model', level='ERROR', error_code=error.code,
             duration_ms=int((time.monotonic() - started) * 1000), **log_fields, **failed_usage,
             exchange=capture_exchange(error={'code': error.code, 'message': error.message}))
        raise
    except Exception as error:
        emit('model.failed', source='model', level='ERROR', exc=error, error_code='internal_error', **log_fields)
        CallAttempt.objects.filter(pk=attempt.pk, status='running').update(
            status='unknown', error_code='internal_error', finished_at=timezone.now())
        raise AIError('internal_error', 'AI 调用发生异常，请联系管理员。', 503, unknown=True) from None


def finish_task(task_id, status, failed_step=None, **values):
    """统一保存终止状态，避免迟到响应覆盖已取消或超时的任务。"""
    with transaction.atomic():
        task = AnalysisTask.objects.select_for_update().get(pk=task_id)
        if task.status in AnalysisTask.TERMINAL:
            return
        if task.status == AnalysisTask.CANCELLING:
            status, values = AnalysisTask.CANCELLED, {}
        task.status, task.stage, task.finished_at = status, 'finished', timezone.now()
        for key, value in values.items():
            setattr(task, key, value)
        task.save()
    emit('task.finished', level='ERROR' if status in (AnalysisTask.FAILED, AnalysisTask.TIMED_OUT) else 'INFO',
         tenant_id=task.tenant_id, actor_id=task.owner_id, task_id=task.pk,
         scenario=task.scenario, status=task.status, error_code=task.error_code, failed_step=failed_step,
         duration_ms=max(0, int((task.finished_at-task.started_at).total_seconds()*1000)) if task.started_at else 0)


def run_task(task_id):
    """执行分析：复核权限、调用模型、校验输出，且只重试明确可重试的错误。"""
    pending = AnalysisTask.objects.filter(pk=task_id, status=AnalysisTask.PENDING).first()
    if pending is None:
        return
    user = get_user_model().objects.get(pk=pending.owner_id)
    try:
        with client_lock(user) as identity:
            task = AnalysisTask.objects.select_for_update().filter(pk=task_id, status=AnalysisTask.PENDING).first()
            if task is None:
                return
            if not task_slots_available(identity):
                # 满并发时保留 pending，并延迟重新投递，不占用 Worker 等待。
                transaction.on_commit(lambda: enqueue(task_id, countdown=5))
                return
            task.status, task.stage, task.started_at = AnalysisTask.RUNNING, 'permissions', timezone.now()
            task.deadline_at = timezone.now() + timedelta(seconds=integer('TASK_TIMEOUT', 600))
            task.save(update_fields=['status', 'stage', 'started_at', 'deadline_at', 'updated_at'])
    except PermissionDenied:
        finish_task(task_id, AnalysisTask.FAILED, error_code='integration_unavailable',
                    error_message='接入系统或外部用户已停用，无法执行任务。')
        return
    emit('task.started', tenant_id=task.tenant_id, actor_id=task.owner_id, task_id=task.pk, scenario=task.scenario, stage='permissions')
    current_step = 'input'
    try:
        ensure_enabled()
        user = get_user_model().objects.get(pk=task.owner_id)
        context = json.loads(decrypt(task.encrypted_input))
        definition = task.scenario_snapshot or scenario(task.scenario, task.tenant_id)
        for retry in range(integer('MAX_RETRIES', 2) + 1):
            task.refresh_from_db()
            if task.status in AnalysisTask.TERMINAL or task.status == AnalysisTask.CANCELLING:
                finish_task(task.pk, AnalysisTask.CANCELLED)
                return
            current_step = 'permissions'
            emit('task.permissions', tenant_id=task.tenant_id, actor_id=task.owner_id, task_id=task.pk, scenario=task.scenario, retry_count=retry)
            user = get_user_model().objects.get(pk=task.owner_id)
            tenant_for(user, str(task.tenant_id))
            if task.scenario_version != definition['version']:
                raise AIError('scenario_version_changed', '场景版本已变更，请重新创建任务。', 409)
            check_sources(task, user)
            emit('task.permissions_checked', tenant_id=task.tenant_id, actor_id=task.owner_id, task_id=task.pk, scenario=task.scenario)
            current_step = 'configure'
            configuration_for(task.tenant_id, task.scenario, task.configuration_id, pinned=True)
            try:
                current_step = 'prepare_model'
                prompt = messages(task.scenario, context['sources'], definition)
                emit('task.prompt_ready', tenant_id=task.tenant_id, actor_id=task.owner_id, task_id=task.pk, scenario=task.scenario)
                current_step = 'model'
                content = invoke(task.configuration_id, task.tenant_id, user.pk, prompt, task=task)
                break
            except AIError as error:
                if not error.retryable or error.unknown or retry == integer('MAX_RETRIES', 2):
                    raise
                time.sleep(min(2 ** retry, 5))
        emit('task.validation', tenant_id=task.tenant_id, actor_id=task.owner_id, task_id=task.pk, stage='validation')
        current_step = 'validate'
        result = validate_output(task.scenario, content, context['sources'], definition)
        metrics = {}
        if task.scenario in ('contract_extract', 'contract_autofill'):
            metrics = {'recognized_count': sum(value is not None for value in result['fields'].values()),
                       'review_count': sum(bool(value and value.get('needs_review')) for value in result['fields'].values())}
        emit('task.validated', tenant_id=task.tenant_id, actor_id=task.owner_id, task_id=task.pk, scenario=task.scenario, **metrics)
        finish_task(task.pk, AnalysisTask.SUCCEEDED, result=result)
    except PermissionDenied:
        finish_task(task.pk, AnalysisTask.FAILED, failed_step=current_step, error_code='permission_denied', error_message='用户或租户权限已失效。')
    except get_user_model().DoesNotExist:
        finish_task(task.pk, AnalysisTask.FAILED, failed_step=current_step, error_code='permission_denied', error_message='用户不存在。')
    except AIError as error:
        status = AnalysisTask.TIMED_OUT if error.code == 'provider_timeout' else AnalysisTask.FAILED
        finish_task(task.pk, status, failed_step=current_step, error_code=error.code, error_message=error.message)
    except Exception as error:
        emit('worker.failed', message='执行器发生异常', level='ERROR', exc=error, tenant_id=task.tenant_id, actor_id=task.owner_id, task_id=task.pk, error_code='internal_error')
        finish_task(task.pk, AnalysisTask.FAILED, failed_step=current_step, error_code='internal_error', error_message='AI 分析异常，请联系管理员。')


def retry_task(task, user, tenant_id, idempotency_key):
    """以新幂等键和保留的输入快照创建重试任务，保留原任务记录。"""
    if task.status not in (AnalysisTask.FAILED, AnalysisTask.TIMED_OUT, AnalysisTask.CANCELLED):
        raise AIError('task_not_retryable', '仅失败、超时或取消的任务可重试。', 409)
    data = {'scenario': task.scenario, 'configuration_id': task.configuration_id,
            'source_type': task.source_type, 'source_id': task.source_id,
            'idempotency_key': idempotency_key, **task.parameters}
    if idempotency_key == task.idempotency_key:
        raise AIError('idempotency_conflict', '人工重试需要新的幂等键。', 409)
    emit('task.retry_requested', tenant_id=tenant_id, actor_id=user.pk, task_id=task.pk, scenario=task.scenario)
    return create_task(user, tenant_id, data, previous=task)


def recover_expired():
    """回收超时任务和调用槽位，外部结果不明确的调用记为未知。"""
    now = timezone.now()
    queued_cutoff = now - timedelta(seconds=integer('QUEUE_TIMEOUT', 3600))
    AnalysisTask.objects.filter(status=AnalysisTask.PENDING, created_at__lt=queued_cutoff).update(
        status=AnalysisTask.FAILED, stage='finished', finished_at=now, error_code='queue_timeout',
        error_message='AI 任务等待超时，请检查任务队列后重试。')
    expired = AnalysisTask.objects.filter(status__in=[AnalysisTask.RUNNING, AnalysisTask.CANCELLING], deadline_at__lte=now)
    for task_id in list(expired.values_list('pk', flat=True)):
        finish_task(task_id, AnalysisTask.TIMED_OUT, error_code='worker_timeout',
                    error_message='AI 任务超时，外部执行结果及费用可能未知。')
    CallAttempt.objects.filter(status='running', deadline_at__lte=now).update(
        status='unknown', error_code='worker_timeout', finished_at=now)


def cleanup(days=None):
    """按不同保留期限清理 AI 输入、结果和用量记录。"""
    recover_expired()
    conversation_cutoff = timezone.now() - timedelta(days=integer('AGENT_RETENTION_DAYS', 7))
    AgentConversation.objects.filter(updated_at__lt=conversation_cutoff).filter(
        Q(busy_until__isnull=True) | Q(busy_until__lte=timezone.now())).delete()
    input_cutoff = timezone.now() - timedelta(days=integer('INPUT_RETENTION_DAYS', 7))
    AnalysisTask.objects.filter(status__in=AnalysisTask.TERMINAL, finished_at__lt=input_cutoff).update(encrypted_input='')
    cutoff = timezone.now() - timedelta(days=days or integer('RESULT_RETENTION_DAYS', 90))
    # 仅删除 AI 自有记录，不删除业务附件；调用记录继续保留不含正文的用量。
    tasks = AnalysisTask.objects.filter(status__in=AnalysisTask.TERMINAL, finished_at__lt=cutoff)
    count = tasks.count()
    tasks.delete()
    log_cutoff = timezone.now() - timedelta(days=integer('USAGE_RETENTION_DAYS', 180))
    CallAttempt.objects.filter(finished_at__lt=log_cutoff).exclude(status='running').delete()
    return count
