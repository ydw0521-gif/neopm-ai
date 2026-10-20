"""统一助手接口，沿用独立 AI 身份及租户边界。"""
from django.utils import timezone
from rest_framework import serializers

from . import agent
from .contracts import services as contracts
from .contracts.views import StrictSerializer, EditSerializer, ConfirmSerializer
from .errors import AIError
from .models import AgentConversation, ModelConfiguration
from .views import AIView, response


class CreateSerializer(StrictSerializer):
    configuration_id = serializers.IntegerField(min_value=1, required=False)


class MessageSerializer(StrictSerializer):
    request_id = serializers.UUIDField()
    message = serializers.CharField(max_length=8000, required=False, allow_blank=True, default='')
    files = serializers.ListField(child=serializers.FileField(), max_length=5, required=False)


class OptionsView(AIView):
    def get(self, request):
        choices = ModelConfiguration.objects.filter(tenant_id=self.tenant_id, is_enabled=True, protocol='chat_completions').exclude(encrypted_api_key='')
        from .conf import option
        from .contracts.business import backend
        simulation = str(option('CONTRACT_SIMULATION', 'false')).lower() in ('true', '1', 'yes')
        if simulation:
            backend()  # 非本地环境不能把模拟开关当作可用业务能力。
        return response({'models': list(choices.values('id', 'name', 'model')),
                         'simulation': simulation,
                         'file_types': ['txt', 'pdf', 'docx'], 'max_files': 5, 'max_file_bytes': 10485760})


class ConversationsView(AIView):
    def get(self, request):
        records = AgentConversation.objects.filter(owner_id=request.user.pk, tenant_id=self.tenant_id)[:50]
        return response([{'id': str(item.pk), 'title': item.title, 'configuration_id': item.configuration_id,
                          'updated_at': item.updated_at.isoformat()} for item in records])

    def post(self, request):
        serializer = CreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = agent.create(request.user, self.tenant_id, serializer.validated_data.get('configuration_id'))
        return response(agent.present(item, request.user, self.tenant_id), 201)


class ConversationView(AIView):
    def get(self, request, conversation_id):
        return response(agent.present(agent.get(request.user, self.tenant_id, conversation_id), request.user, self.tenant_id))

    def delete(self, request, conversation_id):
        item = agent.get(request.user, self.tenant_id, conversation_id)
        # CAS：不允许删除已开始运行或在读取之后启动的会话。
        from django.db.models import Q
        deleted, _ = AgentConversation.objects.filter(pk=item.pk).filter(
            Q(busy_until__isnull=True) | Q(busy_until__lte=timezone.now())).delete()
        if not deleted:
            raise AIError('conversation_busy', '助手正在处理消息，暂不能删除对话。', 409)
        return response({'deleted': True})


class MessageView(AIView):
    def post(self, request, conversation_id):
        serializer = MessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        uploads = request.FILES.getlist('files')
        if not data['message'].strip() and not uploads:
            raise AIError('message_required', '请输入问题或上传附件。')
        return response(agent.reply(agent.get(request.user, self.tenant_id, conversation_id), request.user,
            self.tenant_id, data['message'], uploads, data['request_id']))


class DraftView(AIView):
    def scoped(self, request, conversation_id, draft_id):
        item = agent.get(request.user, self.tenant_id, conversation_id)
        if item.busy_until and item.busy_until > timezone.now():
            raise AIError('conversation_busy', '助手正在处理消息，请稍后编辑草稿。', 409)
        if str(draft_id) not in agent.decode(item)['drafts']:
            raise AIError('draft_unavailable', '草稿未关联到当前对话或无权访问。', 404)
        return contracts.get(request.user, self.tenant_id, draft_id)

    def patch(self, request, conversation_id, draft_id):
        serializer = EditSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        draft = contracts.update(self.scoped(request, conversation_id, draft_id), request.user,
                                 self.tenant_id, serializer.validated_data)
        return response(contracts.preview(draft, request.user, self.tenant_id)[0])


class ConfirmView(DraftView):
    def post(self, request, conversation_id, draft_id):
        serializer = ConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        draft = contracts.confirm(self.scoped(request, conversation_id, draft_id), request.user,
                                  self.tenant_id, serializer.validated_data)
        return response(contracts.preview(draft, request.user, self.tenant_id)[0])
