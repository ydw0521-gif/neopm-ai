"""仅测试使用的业务服务替身，不是原业务模型。"""
from django.db import models


class Schema(models.Model):
    tenant_id = models.PositiveBigIntegerField()
    owner_id = models.PositiveBigIntegerField()
    config = models.JSONField(default=dict)


class Master(models.Model):
    tenant_id = models.PositiveBigIntegerField()
    owner_id = models.PositiveBigIntegerField()
    field = models.CharField(max_length=80)
    name = models.CharField(max_length=200)
    percentage = models.CharField(max_length=20, null=True)
    is_active = models.BooleanField(default=True)


class Contract(models.Model):
    tenant_id = models.PositiveBigIntegerField()
    owner_id = models.PositiveBigIntegerField()
    idempotency_key = models.CharField(max_length=100)
    payload_hash = models.CharField(max_length=64)
    payload = models.JSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['tenant_id', 'idempotency_key'], name='fixture_contract_key')]


class Term(models.Model):
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE)
    payload = models.JSONField()
