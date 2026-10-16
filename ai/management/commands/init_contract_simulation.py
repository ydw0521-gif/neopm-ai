from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from ai.contracts.simulation import create_demo, guard, seed
from ai.identity import tenant_for


class Command(BaseCommand):
    help = 'Initialize synthetic reference data for explicitly enabled local contract simulation.'

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument('--username')
        group.add_argument('--all-local-users', action='store_true')
        parser.add_argument('--demo-draft', action='store_true', help='Create a fixed demo conversation and draft without invoking a model or saving contracts.')

    def handle(self, *args, **options):
        guard()
        users = get_user_model().objects.filter(is_active=True, is_locked=False)
        if options['username']:
            users = users.filter(username=options['username'])
        count, demos = 0, 0
        for user in users:
            try:
                tenant_id = tenant_for(user)
            except Exception:
                if options['username']:
                    raise CommandError('用户或租户不可用。') from None
                continue
            seed(user, tenant_id)
            if options['demo_draft']:
                demos += int(create_demo(user, tenant_id))
            count += 1
        if not count:
            raise CommandError('没有找到可初始化模拟资料的本地用户。')
        self.stdout.write(self.style.SUCCESS(f'Initialized simulation references for {count} local users and {demos} demo drafts; no model calls or saved contracts.'))
