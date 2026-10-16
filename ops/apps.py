from django.apps import AppConfig


class OpsConfig(AppConfig):
    """注册运维日志及 worker 生命周期事件。"""
    name = 'ops'
    default_auto_field = 'django.db.models.BigAutoField'

    def ready(self):
        from . import signals  # noqa: F401
