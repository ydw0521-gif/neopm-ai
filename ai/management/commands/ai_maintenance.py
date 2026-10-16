from django.core.management.base import BaseCommand

from ai.services import cleanup


class Command(BaseCommand):
    help = 'Recover expired AI tasks and remove expired AI results (never business data).'

    def handle(self, *args, **options):
        count = cleanup()
        self.stdout.write(self.style.SUCCESS('Removed %s expired AI tasks.' % count))
