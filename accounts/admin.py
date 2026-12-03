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
from .models import IdentitySource, IdentityTenantBinding, LocalRole
from django import forms


@admin.register(IntegrationClient)
class IntegrationClientAdmin(admin.ModelAdmin):
    list_display = ('name', 'tenant', 'is_active', 'max_concurrency', 'max_pending')
    readonly_fields = ('id', 'secret_hash', 'credential_version', 'tenant', 'scopes', 'name',
                       'identity_source',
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
    readonly_fields = ('client', 'external_id', 'user', 'tenant_binding')

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ConnectionAdmin(admin.ModelAdmin):
    """身份接入配置由专用 API 校验和创建，后台仅允许超级管理员停用。"""
    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(IdentitySource)
class IdentitySourceAdmin(ConnectionAdmin):
    list_display = ('name', 'owner_tenant', 'is_active')
    fields = ('id', 'name', 'owner_tenant', 'mapping', 'created_at', 'is_active')
    readonly_fields = ('id', 'name', 'owner_tenant', 'mapping', 'created_at')


@admin.register(IdentityTenantBinding)
class IdentityTenantBindingAdmin(ConnectionAdmin):
    list_display = ('source', 'external_tenant_id', 'tenant', 'is_active')
    readonly_fields = ('source', 'external_tenant_id', 'tenant')


class LocalRoleForm(forms.ModelForm):
    class Meta:
        model = LocalRole
        fields = ('tenant', 'name', 'is_active', 'members')

    def clean(self):
        values = super().clean()
        tenant = values.get('tenant')
        if tenant:
            if IdentityTenantBinding.objects.filter(tenant=tenant).exists():
                raise forms.ValidationError('外部数据空间的角色应在原系统维护。')
            members = values.get('members')
            if members is not None and (members.exclude(tenant=tenant).exists() or members.filter(is_integration_identity=True).exists()):
                raise forms.ValidationError('角色成员必须是当前数据空间的本地用户。')
            if self.instance.pk and self.instance.tenant_id != tenant.pk:
                raise forms.ValidationError('已有角色不能移动到其他数据空间。')
        return values


@admin.register(LocalRole)
class LocalRoleAdmin(admin.ModelAdmin):
    form = LocalRoleForm
    list_display = ('name', 'tenant', 'is_active')
    filter_horizontal = ('members',)

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False
