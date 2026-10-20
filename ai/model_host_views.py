from rest_framework import serializers
from . import model_hosts
from .views import AIView, response


class HostInput(serializers.Serializer):
    hostname = serializers.CharField(max_length=500)
    label = serializers.CharField(max_length=100, allow_blank=True, required=False)
    is_enabled = serializers.BooleanField(required=False)

    def to_internal_value(self, data):
        if not hasattr(data, 'keys') or set(data.keys()) - set(self.fields):
            raise serializers.ValidationError({'non_field_errors': ['包含不支持的字段。']})
        return super().to_internal_value(data)


class ModelHostsView(AIView):
    def get(self, request):
        return response(model_hosts.listing(request.user, self.tenant_id))

    def post(self, request):
        model_hosts.authorize(request.user, self.tenant_id)
        serializer = HostInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        item, created = model_hosts.save(request.user, self.tenant_id, serializer.validated_data)
        return response({'hostname': item.hostname, 'label': item.label, 'is_enabled': item.is_enabled}, 201 if created else 200)
