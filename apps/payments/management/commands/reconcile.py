import json

from django.core.management.base import BaseCommand

from apps.payments.reconciliation import reconcile_with_provider


class Command(BaseCommand):
    help = "Run PaySplit reconciliation against the payment provider and ledger invariants."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=2)

    def handle(self, *args, **opts):
        summary = reconcile_with_provider(days=opts["days"])
        self.stdout.write(json.dumps(summary, indent=2))
