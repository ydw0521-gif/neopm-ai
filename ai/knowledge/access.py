"""管理能力不授予阅读能力；角色来自数据空间绑定的权威身份源。"""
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


def allowed_bases(user, tenant_id, queryset):
    roles = role_ids(user, tenant_id)
    grants = KnowledgeBaseGrant.objects.filter(role_id__in=roles, base__tenant_id=tenant_id).values('base_id')
    return queryset.filter(tenant_id=tenant_id).filter(Q(access_mode='all') | Q(access_mode='restricted', pk__in=grants))


def allowed_documents(user, tenant_id, queryset):
    roles = role_ids(user, tenant_id)
    bases = KnowledgeBaseGrant.objects.filter(role_id__in=roles, base__tenant_id=tenant_id).values('base_id')
    documents = KnowledgeDocumentGrant.objects.filter(role_id__in=roles, document__tenant_id=tenant_id).values('document_id')
    return queryset.filter(tenant_id=tenant_id, base__tenant_id=tenant_id).filter(
        Q(base__access_mode='all') | Q(base__access_mode='restricted', base_id__in=bases)
    ).filter(Q(access_mode='inherit') | Q(access_mode='restricted', pk__in=documents))


def policy_data(item):
    return {'access_mode': item.access_mode,
            'allowed_role_ids': list(item.role_grants.order_by('role_id').values_list('role_id', flat=True)),
            'identity_source': source_key(item.tenant_id)}


def validate_policy(item, values, tenant_id):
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


def save_policy(item, mode, roles):
    item.access_mode = mode
    item.save(update_fields=['access_mode', 'updated_at'])
    item.role_grants.all().delete()
    if hasattr(item, 'base_id'):
        KnowledgeDocumentGrant.objects.bulk_create([KnowledgeDocumentGrant(document=item, role_id=role) for role in roles])
    else:
        KnowledgeBaseGrant.objects.bulk_create([KnowledgeBaseGrant(base=item, role_id=role) for role in roles])
    emit('knowledge.access.updated', message='知识资料访问范围已更新', tenant_id=item.tenant_id,
         **({'document_id': str(item.pk)} if hasattr(item, 'base_id') else {'knowledge_base_id': str(item.pk)}))
