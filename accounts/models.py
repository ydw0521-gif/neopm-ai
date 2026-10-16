from django.contrib.auth.models import AbstractUser
from django.db import models


class Tenant(models.Model):
    """独立服务的租户作用域；与原系统租户的映射由后续接入约定。"""
    name = models.CharField(max_length=100, unique=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class User(AbstractUser):
    """本服务独立账号，原系统 JWT 不默认视为本服务登录凭证。"""
    tenant = models.ForeignKey(Tenant, null=True, blank=True, on_delete=models.PROTECT)
    is_locked = models.BooleanField(default=False)
