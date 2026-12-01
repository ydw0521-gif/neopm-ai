"""Create the initial administrator only in an empty user database."""
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand
from django.db import transaction
from accounts.models import Tenant, User


class Command(BaseCommand):
    help = '空用户库初始化 opsadmin，首次登录必须修改密码；已有账号不做修改。'

    def handle(self, *args, **options):
        with transaction.atomic():
            if User.objects.exists():
                self.stdout.write('已有账号，跳过管理员初始化。')
                return
            tenant, _ = Tenant.objects.get_or_create(name='运维租户')
            user, created = User.objects.get_or_create(username='opsadmin', defaults={
                'password': make_password('123456'), 'tenant': tenant,
                'is_staff': True, 'is_superuser': True, 'must_change_password': True,
            })
        self.stdout.write('已创建初始管理员 opsadmin，首次登录必须修改密码。' if created
                          else '已有账号，跳过管理员初始化。')
