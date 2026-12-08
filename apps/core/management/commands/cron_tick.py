import json

from django.core.management.base import BaseCommand

from apps.core.cron import run_cron_tick


class Command(BaseCommand):
    help = "Run one PaySplit periodic scheduler tick locally."

    def add_arguments(self, parser):
        parser.add_argument("--reconcile", action="store_true", help="Also run full provider reconciliation.")

    def handle(self, *args, **opts):
        res = run_cron_tick(include_provider_recon=opts["reconcile"])
        self.stdout.write(json.dumps(res, indent=2))
