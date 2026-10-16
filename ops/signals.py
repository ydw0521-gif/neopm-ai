"""采集 worker 就绪和停止事件，普通业务初始化不触发额外数据库查询。"""
from celery.signals import setup_logging, worker_ready, worker_shutdown
from .events import emit


@setup_logging.connect
def configure_logging(**kwargs):
    """worker 与 Web 使用相同脱敏处理器，避免 Celery 重建原始日志格式。"""
    from django.conf import settings
    from logging.config import dictConfig
    if settings.OPS_LOG_ENABLED:
        dictConfig(settings.LOGGING)


@worker_ready.connect
def ready(**kwargs):
    emit('worker.ready', message='任务执行器已就绪', source='worker')


@worker_shutdown.connect
def stopping(**kwargs):
    emit('worker.stopping', message='任务执行器正在停止', source='worker')
