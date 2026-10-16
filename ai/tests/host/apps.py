from django.apps import AppConfig


class FixtureCoreConfig(AppConfig):
    name = 'ai.tests.host'
    label = 'core'
    default_auto_field = 'django.db.models.BigAutoField'
