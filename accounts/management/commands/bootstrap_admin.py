"""交互创建带租户的管理员，不提供默认密码。"""
import getpass
import os
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from accounts.models import Tenant, User


class Command(BaseCommand):
    help = '创建独立 AI 服务的租户及管理员；密码交互输入或来自指定环境变量。'

    def add_arguments(self, parser):
        parser.add_argument('--tenant', default='本地开发租户')
        parser.add_argument('--username', default='admin')
        parser.add_argument('--password-env')

    def handle(self, *args, **options):
        """验证密码并事务创建，已有账号拒绝覆盖。"""
        if User.objects.filter(username=options['username']).exists():
            raise CommandError('账号已存在；本命令不会修改已有账号或密码。')
        if options['password_env']:
            password = os.environ.get(options['password_env'], '')
        else:
            password = getpass.getpass('管理员密码: ')
            if password != getpass.getpass('再次输入密码: '):
                raise CommandError('两次密码不同。')
        try:
            validate_password(password, User(username=options['username']))
        except ValidationError as error:
            raise CommandError('; '.join(error.messages)) from None
        with transaction.atomic():
            tenant, _ = Tenant.objects.get_or_create(name=options['tenant'])
            User.objects.create_superuser(username=options['username'], password=password, tenant=tenant)
        self.stdout.write(self.style.SUCCESS('已创建租户与管理员，未输出密码。'))
