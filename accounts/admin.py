from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import Tenant, User


@admin.register(User)
class AIUserAdmin(UserAdmin):
    """在原用户管理界面补充租户与锁定状态。"""
    fieldsets = UserAdmin.fieldsets + (('AI 服务', {'fields': ('tenant', 'is_locked')}),)
    add_fieldsets = UserAdmin.add_fieldsets + (('AI 服务', {'fields': ('tenant',)}),)


admin.site.register(Tenant)
