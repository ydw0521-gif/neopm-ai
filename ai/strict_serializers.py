from collections.abc import Mapping
from rest_framework import serializers

class StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if not isinstance(data, Mapping):
            raise serializers.ValidationError({'non_field_errors': ['请求必须为对象。']})
        unknown = set(data) - self.fields.keys()
        if unknown:
            raise serializers.ValidationError({'non_field_errors': ['包含不支持的请求字段。']})
        return super().to_internal_value(data)


