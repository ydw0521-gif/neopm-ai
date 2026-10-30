from datetime import timedelta

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from .central import systems_for
from .docker_sources import DockerSourceError, inventory, read_docker
from .permissions import can_switch_tenant
from .source_models import DockerLogSource
from .views import OpsView


class DockerSourceSerializer(serializers.ModelSerializer):
    kind = serializers.CharField(default='docker', read_only=True)
    id = serializers.RegexField(r'^[a-zA-Z0-9_.-]{1,80}$', max_length=80)
    project = serializers.RegexField(r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$', required=False, allow_blank=True)
    services = serializers.ListField(child=serializers.RegexField(r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$'), max_length=30, required=False)
    containers = serializers.ListField(child=serializers.RegexField(r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$'), max_length=20, required=False)
    def validate_id(self, value):
        if self.instance:
            if value != self.instance.pk:
                raise ValidationError('来源标识创建后不能修改。')
        elif value in systems_for(self.context['request'].user) or DockerLogSource.objects.filter(pk=value).exists():
            raise ValidationError('来源标识已被使用；请选择其他标识。')
        return value

    class Meta:
        model = DockerLogSource
        fields = ['kind', 'id', 'name', 'project', 'services', 'containers', 'is_enabled', 'updated_at']
        read_only_fields = ['updated_at']

    def validate(self, attrs):
        def value(key, default):
            return attrs.get(key, getattr(self.instance, key, default))
        project, services, containers = value('project', ''), value('services', []), value('containers', [])
        if bool(project) == bool(containers):
            raise ValidationError('请选择一个 Compose 项目，或指定容器名称；两种方式不能同时使用。')
        if services and not project:
            raise ValidationError('服务筛选仅适用于 Compose 项目。')
        return attrs


class SourceView(OpsView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not can_switch_tenant(request.user):
            raise PermissionDenied('配置日志来源需要统一运维权限。')


class SourceListView(SourceView):
    def get(self, request):
        return Response({'result': '1', 'data': {'items': DockerSourceSerializer(
            DockerLogSource.objects.all(), many=True).data}})

    def post(self, request):
        if DockerLogSource.objects.count() >= 100:
            raise ValidationError('最多配置 100 个日志来源。')
        if request.data.get('kind', 'docker') != 'docker':
            raise ValidationError('仅支持 Docker 日志来源。')
        serializer = DockerSourceSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                serializer.save(updated_by=request.user.pk)
        except IntegrityError:
            raise ValidationError('来源标识已存在。') from None
        return Response({'result': '1', 'data': serializer.data}, status=201)


class SourceDetailView(SourceView):
    def patch(self, request, pk):
        source = get_object_or_404(DockerLogSource, pk=pk)
        serializer = DockerSourceSerializer(source, data=request.data,
            partial=True, context={'request': request})
        serializer.is_valid(raise_exception=True)
        serializer.save(updated_by=request.user.pk)
        return Response({'result': '1', 'data': serializer.data})


class SourceProbeView(SourceView):
    def post(self, request, pk):
        source = get_object_or_404(DockerLogSource, pk=pk)
        end = timezone.now()
        try:
            result = read_docker(source.system(), {}, end - timedelta(hours=24), end, limit=3)
        except DockerSourceError as error:
            return Response({'result': '0', 'message': str(error)}, status=503)
        return Response({'result': '1', 'data': result})


class DockerContainersView(SourceView):
    def get(self, request):
        try:
            return Response({'result': '1', 'data': {'items': inventory()}})
        except DockerSourceError as error:
            return Response({'result': '0', 'message': str(error)}, status=503)
