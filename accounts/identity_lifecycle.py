"""Changes to an identity authority revoke old identities and explicit grants."""
import hashlib
import json

from django.db.models import F, Q

from .models import ExternalIdentity, IntegrationClient, User


def usage(source):
    from ai.knowledge.models import KnowledgeBase, KnowledgeDocument
    spaces = source.bindings.values('tenant_id')
    restricted = Q(access_mode='restricted') | Q(organization_policy__mode='restricted')
    return {
        'clients': IntegrationClient.objects.filter(identity_source=source).count(),
        'identities': ExternalIdentity.objects.filter(
            Q(client__identity_source=source) | Q(tenant_binding__source=source)).count(),
        'bases': KnowledgeBase.objects.filter(tenant_id__in=spaces).filter(restricted).count(),
        'documents': KnowledgeDocument.objects.filter(tenant_id__in=spaces, is_deleted=False).filter(restricted).count(),
    }


def revision(source):
    values = [source.name, source.is_active, source.is_deleted, source.data_source_id, source.multi_tenant,
        source.encrypted_connection, source.mapping,
        list(source.bindings.order_by('pk').values_list('pk', 'tenant_id', 'external_tenant_id', 'is_active')), usage(source)]
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def reset_access(source, deleting=False):
    from ai.knowledge.models import KnowledgeBase, KnowledgeDocument, KnowledgeBaseGrant, KnowledgeDocumentGrant
    spaces = list(source.bindings.values_list('tenant_id', flat=True))
    clients = IntegrationClient.objects.filter(identity_source=source)
    list(clients.select_for_update().order_by('pk').values_list('pk', flat=True))
    clients.update(credential_version=F('credential_version') + 1,
        **({'is_active': False} if deleting else {}))
    identities = ExternalIdentity.objects.filter(Q(client__identity_source=source) | Q(tenant_binding__source=source))
    User.objects.filter(pk__in=identities.values('user_id'), is_integration_identity=True).update(is_active=False)
    # Historical accounts and their business records remain; new identities get new accounts.
    identities.delete()
    bases = KnowledgeBase.objects.filter(tenant_id__in=spaces)
    documents = KnowledgeDocument.objects.filter(tenant_id__in=spaces)
    list(bases.select_for_update().order_by('pk').values_list('pk', flat=True))
    list(documents.select_for_update().order_by('pk').values_list('pk', flat=True))
    KnowledgeBaseGrant.objects.filter(base__in=bases).delete()
    KnowledgeDocumentGrant.objects.filter(document__in=documents).delete()
    denied = {'mode': 'restricted', 'organization_ids': [], 'include_descendants': False}
    bases.filter(organization_policy__mode='restricted').update(organization_policy=denied)
    documents.filter(organization_policy__mode='restricted').update(organization_policy=denied)
