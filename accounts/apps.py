from django.apps import AppConfig


class AccountsConfig(AppConfig):
    """注册独立服务的用户与租户，不依赖原业务用户表。"""
    name = 'accounts'
    default_auto_field = 'django.db.models.BigAutoField'
