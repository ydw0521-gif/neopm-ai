"""业务表导入与保存共用的配置校验。"""
from rest_framework import serializers

from ai.strict_serializers import StrictSerializer


class TableInput(StrictSerializer):
    table = serializers.RegexField(r'\A[A-Za-z_][A-Za-z0-9_]{0,62}\Z')
    columns = serializers.ListField(child=serializers.RegexField(r'\A[A-Za-z_][A-Za-z0-9_]{0,62}\Z'),
                                    min_length=1, max_length=5000)


class DetailInput(TableInput):
    key = serializers.RegexField(r'\A[a-z][a-z0-9_]{0,49}\Z')
    label = serializers.CharField(max_length=100, required=False, allow_blank=True)


class ImportInput(TableInput):
    connection_id = serializers.IntegerField(min_value=1)
    details = DetailInput(many=True, required=False)
    scenario = serializers.CharField(max_length=50, required=False)
