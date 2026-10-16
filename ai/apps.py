from django.apps import AppConfig


class AIConfig(AppConfig):
    """向 Django 注册独立的 AI 应用。"""
    name = 'ai'
    verbose_name = 'AI 助手'
    default_auto_field = 'django.db.models.BigAutoField'
