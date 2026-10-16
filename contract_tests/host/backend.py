import unicodedata
from django.db import transaction

from ai.contracts.services import digest
from ai.errors import AIError
from .models import Contract, Master, Schema, Term


def folded(value):
    return ''.join(unicodedata.normalize('NFKC', value).split()).casefold()


class FixtureBackend:
    def describe(self, user, tenant_id, target, project_id):
        config = Schema.objects.filter(tenant_id=tenant_id, owner_id=user.pk).first()
        if not config or target != 'contract':
            raise AIError('business_access_denied', '无权访问目标合同应用。', 403)
        if project_id and not Master.objects.filter(pk=project_id, tenant_id=tenant_id, owner_id=user.pk,
                                                    field='project_id', is_active=True).exists():
            raise AIError('business_access_denied', '无权访问项目。', 403)
        result = config.config.copy()
        if project_id:
            result['defaults'] = result['defaults'] | {'project_id': project_id}
        return result

    def candidates(self, user, tenant_id, target, field, text, selected_id, context):
        rows = Master.objects.filter(tenant_id=tenant_id, owner_id=user.pk, field=field, is_active=True)
        if selected_id:
            rows = rows.filter(pk=selected_id)
        return [{'id': row.pk, 'label': row.name, 'match': 'exact' if folded(row.name) == folded(text) else 'similar',
                 'percentage': row.percentage} for row in rows.order_by('pk')[:21]]

    def validate(self, user, tenant_id, target, values, terms, context):
        if context.get('risk_blocked'):
            return [{'field': 'name', 'code': 'business_risk', 'message': '业务保存风险校验未通过。', 'blocking': True}]
        return []

    def save(self, user, tenant_id, target, values, terms, context, idempotency_key):
        # 模拟业务端最终再次校验与主从原子保存，唯一约束保证幂等。
        current = self.describe(user, tenant_id, target, values.get('project_id'))
        if self.validate(user, tenant_id, target, values, terms, current):
            raise AIError('business_risk', '业务保存风险校验未通过。', 409)
        for field, value in values.items():
            if field.endswith('_id') and value is not None:
                if not Master.objects.filter(tenant_id=tenant_id, owner_id=user.pk, pk=value,
                                             field=field, is_active=True).exists():
                    raise AIError('business_access_denied', '业务基础资料权限已变化。', 403)
        payload = {'values': values, 'terms': terms}
        with transaction.atomic():
            obj, created = Contract.objects.get_or_create(tenant_id=tenant_id, idempotency_key=idempotency_key,
                defaults={'owner_id': user.pk, 'payload_hash': digest(payload), 'payload': payload})
            if obj.owner_id != user.pk or obj.payload_hash != digest(payload):
                raise AIError('idempotency_conflict', '业务保存幂等冲突。', 409)
            if created:
                for row in terms:
                    Term.objects.create(contract=obj, payload=row)
                if current.get('fail_after_terms'):
                    raise RuntimeError('rollback-test-only')
        if created and current.get('timeout_after_commit'):
            raise TimeoutError('test-private-error-not-for-client')
        return {'id': obj.pk, 'object_type': 'contract', 'private_extra': 'must-never-return'}
