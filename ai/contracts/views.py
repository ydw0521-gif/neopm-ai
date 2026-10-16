from collections.abc import Mapping

from django.db import transaction
from rest_framework import serializers

from ai.errors import AIError
from ai.models import ContractDraft
from ai.views import AIView, response
from . import services
from .schema import FIELDS


class StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if not isinstance(data, Mapping):
            raise serializers.ValidationError({'non_field_errors': ['请求必须为对象。']})
        unknown = set(data) - self.fields.keys()
        if unknown:
            raise serializers.ValidationError({'non_field_errors': ['包含不支持的请求字段。']})
        return super().to_internal_value(data)


class CreateSerializer(StrictSerializer):
    task_id = serializers.UUIDField()
    target = serializers.RegexField(r'^[A-Za-z0-9_-]{1,100}$', default='contract')
    project_id = serializers.IntegerField(min_value=1, required=False)


class EditSerializer(StrictSerializer):
    revision = serializers.IntegerField(min_value=1)
    values = serializers.DictField(required=False)
    reset_fields = serializers.ListField(child=serializers.ChoiceField(choices=list(FIELDS)), max_length=len(FIELDS), required=False)
    terms = serializers.ListField(child=serializers.DictField(), max_length=50, required=False)
    reset_terms = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        if 'terms' in attrs and attrs.get('reset_terms'):
            raise serializers.ValidationError('不能同时修改和重置付款条款。')
        if set(attrs.get('values', {})) & set(attrs.get('reset_fields', [])):
            raise serializers.ValidationError('不能同时修改和重置同一个字段。')
        return attrs


class ConfirmSerializer(StrictSerializer):
    revision = serializers.IntegerField(min_value=1)
    preview_hash = serializers.RegexField(r'^[0-9a-f]{64}$')
    confirm = serializers.BooleanField()


class FieldsView(AIView):
    def get(self, request):
        return response({'fields': list(FIELDS.values()), 'scenario': 'contract_autofill',
                         'file_types': ['txt', 'pdf', 'docx'], 'ocr_supported': False,
                         'notice': '扫描件需先完成OCR；实际必填、默认和资料候选以草稿接口的业务配置为准。'})


class SimulationRecordView(AIView):
    def get(self, request, record_id):
        from .simulation import receipt
        return response(receipt(request.user, self.tenant_id, record_id))


class DraftListView(AIView):
    def post(self, request):
        serializer = CreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        draft, created = services.create(request.user, self.tenant_id, serializer.validated_data)
        return response(services.preview(draft, request.user, self.tenant_id)[0], 201 if created else 200)


class DraftDetailView(AIView):
    def get(self, request, draft_id):
        draft = services.get(request.user, self.tenant_id, draft_id)
        return response(services.preview(draft, request.user, self.tenant_id)[0])

    def patch(self, request, draft_id):
        serializer = EditSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        draft = services.update(services.get(request.user, self.tenant_id, draft_id), request.user,
                                self.tenant_id, serializer.validated_data)
        return response(services.preview(draft, request.user, self.tenant_id)[0])

    def delete(self, request, draft_id):
        draft = services.get(request.user, self.tenant_id, draft_id)
        # CAS 防止确认保存与草稿删除同时发生。
        with transaction.atomic():
            draft = ContractDraft.objects.select_for_update().filter(pk=draft.pk).first()
            if draft is None:
                raise AIError('draft_unavailable', '合同草稿不存在或无权访问。', 404)
            if draft.status != 'draft':
                raise AIError('draft_locked', '已提交的草稿需保留业务幂等记录，不能删除。', 409)
            draft.delete()
        return response({'deleted': True})


class DraftConfirmView(AIView):
    def post(self, request, draft_id):
        serializer = ConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        draft = services.confirm(services.get(request.user, self.tenant_id, draft_id), request.user,
                                 self.tenant_id, serializer.validated_data)
        return response(services.preview(draft, request.user, self.tenant_id)[0])
