from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from .central import systems_for
from .file_sources import FileSourceError, allowed_roots, directory_path, read_files, validate_pattern
from .permissions import can_switch_tenant
from .source_models import DockerLogSource, FileLogSource
from .docker_sources import DockerSourceError, inventory, read_docker
from .views import OpsView


class SourceSerializer(serializers.ModelSerializer):
    kind = serializers.CharField(default='file', read_only=True)
    id = serializers.RegexField(r'^[a-zA-Z0-9_.-]{1,80}$', max_length=80)
    service = serializers.RegexField(r'^[a-zA-Z0-9_.-]{1,80}$', max_length=80)
    encoding = serializers.ChoiceField(choices=['utf-8', 'gb18030'])

    class Meta:
        model = FileLogSource
        fields = ['kind', 'id', 'name', 'directory', 'pattern', 'encoding', 'timezone', 'service', 'is_enabled', 'updated_at']
        read_only_fields = ['updated_at']

    def validate_id(self, value):
        if self.instance:
            if value != self.instance.pk:
                raise ValidationError('来源标识创建后不能修改。')
        elif value in systems_for(self.context['request'].user) or FileLogSource.objects.filter(pk=value).exists() or DockerLogSource.objects.filter(pk=value).exists():
            raise ValidationError('来源标识已被使用；请选择其他标识。')
        return value

    def validate_directory(self, value):
        try:
            return str(directory_path(value))
        except FileSourceError as error:
            raise ValidationError(str(error)) from None

    def validate_pattern(self, value):
        try:
            return validate_pattern(value)
        except FileSourceError as error:
            raise ValidationError(str(error)) from None

    def validate_timezone(self, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValidationError('请填写有效的时区，例如 Asia/Hong_Kong 或 UTC。') from None
        return value


class DockerSourceSerializer(serializers.ModelSerializer):
    kind = serializers.CharField(default='docker', read_only=True)
    id = serializers.RegexField(r'^[a-zA-Z0-9_.-]{1,80}$', max_length=80)
    project = serializers.RegexField(r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$', required=False, allow_blank=True)
    services = serializers.ListField(child=serializers.RegexField(r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$'), max_length=30, required=False)
    containers = serializers.ListField(child=serializers.RegexField(r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$'), max_length=20, required=False)
    validate_id = SourceSerializer.validate_id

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


def source_object(pk):
    source = DockerLogSource.objects.filter(pk=pk).first()
    return source or get_object_or_404(FileLogSource, pk=pk)


def serializer_for(source):
    return DockerSourceSerializer if isinstance(source, DockerLogSource) else SourceSerializer


class SourceView(OpsView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not can_switch_tenant(request.user):
            raise PermissionDenied('配置日志来源需要统一运维权限。')


class SourceListView(SourceView):
    def get(self, request):
        try:
            roots = [str(path) for path in allowed_roots()]
            error = ''
        except FileSourceError as failure:
            roots, error = [], str(failure)
        return Response({'result': '1', 'data': {'items': [*DockerSourceSerializer(DockerLogSource.objects.all(), many=True).data,
                *SourceSerializer(FileLogSource.objects.all(), many=True).data],
            'allowed_roots': roots, 'configuration_error': error}})

    def post(self, request):
        if FileLogSource.objects.count() + DockerLogSource.objects.count() >= 100:
            raise ValidationError('最多配置 100 个日志来源。')
        kind = request.data.get('kind', 'file')
        if kind not in ('file', 'docker'):
            raise ValidationError('日志来源类型无效。')
        serializer_class = DockerSourceSerializer if kind == 'docker' else SourceSerializer
        serializer = serializer_class(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                serializer.save(updated_by=request.user.pk)
        except IntegrityError:
            raise ValidationError('来源标识已存在。') from None
        return Response({'result': '1', 'data': serializer.data}, status=201)


class SourceDetailView(SourceView):
    def patch(self, request, pk):
        source = source_object(pk)
        serializer = serializer_for(source)(source, data=request.data,
            partial=True, context={'request': request})
        serializer.is_valid(raise_exception=True)
        serializer.save(updated_by=request.user.pk)
        return Response({'result': '1', 'data': serializer.data})


class SourceProbeView(SourceView):
    def post(self, request, pk):
        source = source_object(pk)
        end = timezone.now()
        try:
            reader = read_docker if isinstance(source, DockerLogSource) else read_files
            result = reader(source.system(), {}, end - timedelta(hours=24), end, limit=3)
        except (FileSourceError, DockerSourceError) as error:
            return Response({'result': '0', 'message': str(error)}, status=503)
        return Response({'result': '1', 'data': result})


class DockerContainersView(SourceView):
    def get(self, request):
        try:
            return Response({'result': '1', 'data': {'items': inventory()}})
        except DockerSourceError as error:
            return Response({'result': '0', 'message': str(error)}, status=503)
