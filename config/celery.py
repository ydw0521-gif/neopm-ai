"""独立 AI 队列，不引用原项目 Celery 应用。"""
import os
from celery import Celery

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
app = Celery('neopm_ai')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()
