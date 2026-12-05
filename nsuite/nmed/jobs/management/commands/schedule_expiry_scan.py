from datetime import datetime, time, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django_q.models import Schedule


class Command(BaseCommand):
    help = "Register the daily 6 AM local-time expiry scan for all agencies."

    def handle(self, *args, **options):
        now = timezone.localtime()
        next_run = datetime.combine(now.date(), time(6), tzinfo=timezone.get_current_timezone())
        if next_run <= now:
            next_run += timedelta(days=1)
        name = "nmed-daily-expiry-scan"
        if Schedule.objects.filter(name=name).count() > 1:
            raise CommandError("Multiple expiry schedules already exist; resolve them before continuing.")
        schedule, created = Schedule.objects.get_or_create(
            name=name,
            defaults={
                "func": "nmed.jobs.expiry_scanner.scan_all_agencies",
                "schedule_type": Schedule.DAILY,
                "next_run": next_run,
                "repeats": -1,
            },
        )
        if not created and (schedule.func != "nmed.jobs.expiry_scanner.scan_all_agencies" or schedule.schedule_type != Schedule.DAILY):
            raise CommandError("An existing schedule with this name has different settings.")
        self.stdout.write("Expiry schedule created." if created else "Expiry schedule already exists.")
