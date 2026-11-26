from celery import shared_task
from .models import AnalysisTask
from .services import run_task
from ops.events import emit, log_context, uuid_value


@shared_task(name='ai.check_model_health', ignore_result=True)
def check_model_health(tenant_id, configuration_id, lease):
    """探测使用有效历史 owner，独立 purpose 计数，不伪造系统业务请求。"""
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from . import circuit
    from .identity import tenant_for
    from .models import ModelConfiguration, CallAttempt
    from .services import invoke
    if circuit.state(tenant_id, configuration_id) != ('HALF_OPEN', int(lease[1])):
        return
    success = False
    try:
        config = ModelConfiguration.objects.filter(tenant_id=tenant_id, pk=configuration_id,
            protocol='chat_completions', is_enabled=True).first()
        if config is None:
            return
        owner = None
        # 只接受真实归属该租户的 owner，管理员切换租户权限不能用来借用身份。
        for attempt in CallAttempt.objects.filter(tenant_id=tenant_id, configuration_id=configuration_id).exclude(
                purpose='health_check').order_by('-created_at')[:20]:
            user = get_user_model().objects.filter(pk=attempt.owner_id, is_active=True).first()
            if user is None or getattr(user, user._meta.get_field(settings.AI_USER_TENANT_FIELD).attname) != tenant_id:
                continue
            try:
                tenant_for(user, str(tenant_id))
            except Exception:
                continue
            owner = user
            break
        if owner is None:
            emit('model_health_check_skipped', tenant_id=tenant_id, configuration_id=configuration_id, reason='no_valid_owner')
            return
        emit('model_health_check_started', tenant_id=tenant_id, configuration_id=configuration_id, purpose='health_check')
        with log_context(tenant_id=tenant_id, actor_id=owner.pk, source='health_check', task_id=None):
            invoke(configuration_id, tenant_id, owner.pk, [{'role': 'user', 'content': 'Reply OK.'}],
                   purpose='health_check', health_scope='agent' if attempt.purpose == 'agent' else 'analysis', request_options={'max_output_tokens': min(config.max_output_tokens, 128),
                       'json_mode': False, 'thinking_mode': 'default'})
        success = True
    except Exception:
        emit('model_health_check_failed', tenant_id=tenant_id, configuration_id=configuration_id, level='WARNING')
    finally:
        circuit.finish(tenant_id, configuration_id, lease, success)


@shared_task(bind=True, name='ai.execute_analysis', ignore_result=True)
def execute_analysis(self, task_id):
    """携带请求关联编号执行任务，上下文退出后不会污染下一条任务。"""
    task = AnalysisTask.objects.filter(pk=task_id).first()
    if task is None:
        return
    headers = self.request.headers or {}
    with log_context(source='worker', request_id=uuid_value(headers.get('request_id')),
                     task_id=task.pk, tenant_id=task.tenant_id, actor_id=task.owner_id):
        emit('worker.received', message='执行器开始处理队列任务', scenario=task.scenario)
        try:
            run_task(task_id)
            emit('worker.completed', message='执行器已完成队列任务处理', scenario=task.scenario)
        except Exception as error:
            emit('worker.failed', message='执行器发生异常', level='ERROR', exc=error, error_code='internal_error')
            raise
