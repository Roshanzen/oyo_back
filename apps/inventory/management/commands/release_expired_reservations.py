from django.core.management.base import BaseCommand
from apps.inventory.services import InventoryService


class Command(BaseCommand):
    help = 'Release expired inventory stock reservations (cPanel cron-safe replacement for Celery Beat).'

    def handle(self, *args, **options):
        released = InventoryService.release_expired_reservations()
        self.stdout.write(self.style.SUCCESS(f'Released {released} expired stock reservation(s).'))
