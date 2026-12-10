"""超级管理员可访问当前空间的知识；业务用户按角色和组织授权。"""
from django.db.models import Q
from rest_framework.exceptions import ValidationError

from django.apps import apps
from .models import KnowledgeBaseGrant, KnowledgeDocumentGrant
from ops.events import emit


def role_catalog(tenant_id):
    if not apps.is_installed('accounts'):
        return []
    from accounts.identity_sources import role_catalog as catalog
    return catalog(tenant_id)


def role_ids(user, tenant_id):
    if not apps.is_installed('accounts'):
        return set()
    from accounts.identity_sources import role_ids as resolve
    return resolve(user, tenant_id)


def source_key(tenant_id):
    if not apps.is_installed('accounts'):
        return 'local'
    from accounts.identity_sources import source_key as resolve
    return resolve(tenant_id)


def is_platform_admin(user):
    return bool(user and user.is_authenticated and user.is_active and user.is_superuser
        and not getattr(user, 'is_integration_identity', False))


def allowed_bases(user, tenant_id, queryset):
    if is_platform_admin(user):
        return queryset.filter(Q(tenant_id=tenant_id) | shared_base_policy())
    roles = role_ids(user, tenant_id)
    grants = KnowledgeBaseGrant.objects.filter(role_id__in=roles, base__tenant_id=tenant_id).values('base_id')
    rows = queryset.filter(tenant_id=tenant_id).filter(Q(access_mode='all') | Q(access_mode='restricted', pk__in=grants))
    local = filter_organizations(user, tenant_id, rows)
    return queryset.filter(Q(pk__in=local.values('pk')) | shared_base_policy())


def allowed_documents(user, tenant_id, queryset):
    if is_platform_admin(user):
        return queryset.filter(Q(tenant_id=tenant_id, base__tenant_id=tenant_id) | shared_document_policy())
    roles = role_ids(user, tenant_id)
    bases = KnowledgeBaseGrant.objects.filter(role_id__in=roles, base__tenant_id=tenant_id).values('base_id')
    documents = KnowledgeDocumentGrant.objects.filter(role_id__in=roles, document__tenant_id=tenant_id).values('document_id')
    rows = queryset.filter(tenant_id=tenant_id, base__tenant_id=tenant_id).filter(
        Q(base__access_mode='all') | Q(base__access_mode='restricted', base_id__in=bases)
    ).filter(Q(access_mode='inherit') | Q(access_mode='restricted', pk__in=documents))
    local = filter_organizations(user, tenant_id, filter_organizations(user, tenant_id, rows, 'base__organization_policy'))
    return queryset.filter(Q(pk__in=local.values('pk')) | shared_document_policy())


def shared_base_policy(prefix=''):
    from accounts.models import Tenant
    return (Q(**{prefix + 'is_shared': True, prefix + 'is_enabled': True, prefix + 'access_mode': 'all',
                 prefix + 'tenant_id__in': Tenant.objects.filter(is_active=True).values('pk')})
            & (Q(**{prefix + 'organization_policy': {}}) | Q(**{prefix + 'organization_policy__mode': 'all'})))


def shared_document_policy():
    # Tenant-specific document grants never carry across tenants, even when IDs match.
    from django.db.models import F
    return (shared_base_policy('base__') & Q(tenant_id=F('base__tenant_id'), access_mode='inherit')
            & (Q(organization_policy={}) | Q(organization_policy__mode='inherit')))


def policy_data(item):
    return {'access_mode': item.access_mode, 'organization_policy': item.organization_policy or {'mode': 'inherit' if hasattr(item, 'base_id') else 'all'},
            'allowed_role_ids': list(item.role_grants.order_by('role_id').values_list('role_id', flat=True)),
            'identity_source': source_key(item.tenant_id)}


def validate_policy(item, values, tenant_id):
    if 'organization_policy' in values:
        values['organization_policy'] = validate_organization_policy(item, values['organization_policy'], tenant_id)
    mode = values.get('access_mode', item.access_mode)
    roles = values.get('allowed_role_ids')
    if mode != 'restricted':
        if roles:
            raise ValidationError('只有指定角色模式可以设置允许访问的角色。')
        return []
    if roles is None:
        roles = list(item.role_grants.values_list('role_id', flat=True)) if item.pk else []
    if not roles:
        raise ValidationError('指定角色模式至少需要选择一个角色。')
    known = {row['id'] for row in role_catalog(tenant_id)}
    if not set(roles) <= known:
        raise ValidationError('所选角色不存在、已停用或不属于当前业务租户。')
    return sorted(set(roles))


def save_policy(item, mode, roles, organization_policy=None):
    item.access_mode = mode
    if organization_policy is not None:
        item.organization_policy = organization_policy
    item.save(update_fields=['access_mode', 'organization_policy', 'updated_at'])
    item.role_grants.all().delete()
    if hasattr(item, 'base_id'):
        KnowledgeDocumentGrant.objects.bulk_create([KnowledgeDocumentGrant(document=item, role_id=role) for role in roles])
    else:
        KnowledgeBaseGrant.objects.bulk_create([KnowledgeBaseGrant(base=item, role_id=role) for role in roles])
    emit('knowledge.access.updated', message='知识资料访问范围已更新', tenant_id=item.tenant_id,
         **({'document_id': str(item.pk)} if hasattr(item, 'base_id') else {'knowledge_base_id': str(item.pk)}))


def organization_catalog(tenant_id):
    if not apps.is_installed('accounts'):
        return []
    from accounts.identity_sources import organization_catalog as catalog
    return catalog(tenant_id)


def validate_organization_policy(item, policy, tenant_id):
    if not isinstance(policy, dict) or set(policy) - {'mode', 'organization_ids', 'include_descendants'}:
        raise ValidationError('组织范围配置无效。')
    modes = ('inherit', 'restricted') if hasattr(item, 'base_id') else ('all', 'restricted')
    mode = policy.get('mode')
    if mode not in modes:
        raise ValidationError('请选择有效的组织范围。')
    ids = policy.get('organization_ids', [])
    descendants = policy.get('include_descendants', False)
    if not isinstance(ids, list) or any(not isinstance(value, str) or not value or len(value) > 128 for value in ids) or type(descendants) is not bool:
        raise ValidationError('组织范围配置无效。')
    if mode != 'restricted':
        if ids or descendants:
            raise ValidationError('仅指定组织模式可设置组织及下级范围。')
        return {'mode': mode}
    if not ids:
        raise ValidationError('请至少选择一个允许访问的组织。')
    known = {row['id'] for row in organization_catalog(tenant_id)}
    if not set(ids) <= known:
        raise ValidationError('所选组织不存在或不属于当前业务租户。')
    if descendants:
        from accounts.identity_sources import binding_for
        binding = binding_for(tenant_id)
        if not binding or 'parent_id' not in binding.source.mapping.get('organizations', {}):
            raise ValidationError('包含下级组织需要配置上级组织字段。')
    return {'mode': mode, 'organization_ids': sorted(set(ids)), 'include_descendants': descendants}


def filter_organizations(user, tenant_id, queryset, field='organization_policy'):
    policies = list(queryset.values_list(field, flat=True))
    restricted = [policy for policy in policies if policy.get('mode') == 'restricted']
    permitted = Q(**{field: {}}) | Q(**{field + '__mode__in': ['all', 'inherit']})
    if not restricted:
        return queryset.filter(permitted)
    from accounts.identity_sources import organization_ids
    catalog = organization_catalog(tenant_id)
    parents = {row['id']: row['parent_id'] for row in catalog}
    own = organization_ids(user, tenant_id) & parents.keys()
    ancestors = set(own)
    for current in own:
        seen = set()
        while current in parents and current not in seen:
            seen.add(current)
            ancestors.add(current)
            current = parents[current]
    for policy in restricted:
        matches = ancestors if policy.get('include_descendants', False) else own
        if matches.intersection(policy.get('organization_ids', [])):
            permitted |= Q(**{field: policy})
    # Recheck the saved policy in SQL so a concurrent narrowing cannot pass as unrestricted.
    return queryset.filter(permitted)
