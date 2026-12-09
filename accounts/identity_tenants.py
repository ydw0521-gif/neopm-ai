"""One original identity directory serves many isolated business tenants."""
import hashlib
from types import SimpleNamespace

from django.db import transaction
from rest_framework.exceptions import PermissionDenied

from . import identity_sources as directory
from .models import IdentitySource, IdentityTenantBinding, Tenant


def create_binding(source, external_id, name):
    # Existing bindings retain their tenant IDs and all existing business records.
    binding = source.bindings.select_related('tenant').filter(external_tenant_id=external_id).first()
    if binding:
        return binding
    digest = hashlib.sha256(f'{source.pk}:{external_id}'.encode()).hexdigest()[:16]
    label = f'{name[:60]} · {external_id[:35]}' if name != external_id else f'原系统租户 {external_id[:85]}'
    if Tenant.objects.filter(name=label).exists():
        label = f'{name[:70]} [{digest}]'
    tenant = Tenant.objects.create(name=label)
    return IdentityTenantBinding.objects.create(source=source, external_tenant_id=external_id, tenant=tenant)


def sync_tenants(source, catalog):
    """Caller holds the source lock; never delete or move existing knowledge."""
    for row in catalog:
        create_binding(source, row['id'], row['name'])


def resolve_binding(source, external_id, user_id):
    if not external_id or len(external_id) > 128 or external_id.strip() != external_id or any(ord(c) < 32 for c in external_id):
        raise PermissionDenied('需要有效的 X-External-Tenant-Id（原系统租户 ID）。')
    with transaction.atomic():
        source = IdentitySource.objects.select_for_update().get(pk=source.pk)
        if not source.is_active or source.is_deleted:
            raise PermissionDenied('身份源已停用。')
        binding = source.bindings.select_related('tenant').filter(external_tenant_id=external_id).first()
        if binding:
            if not binding.is_active or not binding.tenant.is_active:
                raise PermissionDenied('业务租户已停用。')
            directory.external_context(binding, user_id)
            return binding
        # Validate the tenant AND the user before creating any local records.
        candidate = SimpleNamespace(pk=None, source=source, external_tenant_id=external_id,
            is_active=True, tenant=SimpleNamespace(is_active=True))
        directory.external_context(candidate, user_id)
        return create_binding(source, external_id, external_id)
