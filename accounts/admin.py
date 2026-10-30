from django.contrib import admin
from django.db import transaction
from django.contrib.auth.admin import UserAdmin
from .models import Tenant, User


@admin.register(User)
class AIUserAdmin(UserAdmin):
    """在原用户管理界面补充租户与锁定状态。"""
    fieldsets = UserAdmin.fieldsets + (('AI 服务', {'fields': ('tenant', 'is_locked')}),)
    add_fieldsets = UserAdmin.add_fieldsets + (('AI 服务', {'fields': ('tenant',)}),)


admin.site.register(Tenant)


from .models import IntegrationClient, ExternalIdentity


@admin.register(IntegrationClient)
class IntegrationClientAdmin(admin.ModelAdmin):
    list_display = ('name', 'tenant', 'is_active', 'max_concurrency', 'max_pending')
    readonly_fields = ('id', 'secret_hash', 'credential_version', 'tenant', 'scopes', 'name',
                       'read_per_minute', 'write_per_minute', 'burst_per_second', 'max_concurrency', 'max_pending')
    exclude = ('secret_hash',)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        # 管理后台停用同样撤销旧令牌；凭证生成及轮换走管理 API。
        with transaction.atomic():
            current = IntegrationClient.objects.select_for_update().get(pk=obj.pk)
            if current.is_active and not obj.is_active:
                obj.credential_version = current.credential_version + 1
            super().save_model(request, obj, form, change)


@admin.register(ExternalIdentity)
class ExternalIdentityAdmin(admin.ModelAdmin):
    list_display = ('client', 'external_id', 'user', 'is_active')
    readonly_fields = ('client', 'external_id', 'user')

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
