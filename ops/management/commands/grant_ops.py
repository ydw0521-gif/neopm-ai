"""为指定既有用户授予统一运维角色，不重置账号或密码。"""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = '授予日志查看和跨租户切换权限；不自动授予模型配置管理权限。'

    def add_arguments(self, parser):
        parser.add_argument('username')

    def handle(self, *args, **options):
        User = get_user_model()
        user = User.objects.filter(username=options['username']).first()
        if user is None:
            raise CommandError('用户不存在。')
        group, _ = Group.objects.get_or_create(name='AI统一运维')
        permissions = Permission.objects.filter(content_type__app_label='ops',
            codename__in=['view_runtimelog', 'cross_tenant_access'])
        if permissions.count() != 2:
            raise CommandError('请先执行 migrate 创建运维权限。')
        group.permissions.add(*permissions)
        user.groups.add(group)
        self.stdout.write('已授予统一运维权限；原业务及模型配置权限保持原授权。')
