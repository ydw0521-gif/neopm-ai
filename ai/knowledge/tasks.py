from celery import shared_task
from .services import process


@shared_task(name='ai.knowledge.ingest', ignore_result=True)
def ingest(version_id):
    process(version_id)
