from celery import shared_task
from .models import AnalysisTask
from .services import run_task
from ops.events import emit, log_context, uuid_value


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
