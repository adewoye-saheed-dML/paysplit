from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.accounts.models import User


class Command(BaseCommand):
    help = "Create or promote a PaySplit platform administrator."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)
        parser.add_argument("--password", required=True)
        parser.add_argument("--first-name", default="Platform")
        parser.add_argument("--last-name", default="Admin")

    def handle(self, *args, **opts):
        email = opts["email"].strip().lower()
        user, created = User.objects.get_or_create(
            email=email,
            defaults={
                "first_name": opts["first_name"],
                "last_name": opts["last_name"],
                "role": User.Role.ADMIN,
                "is_staff": True,
                "is_superuser": True,
                "email_verified_at": timezone.now(),
            },
        )
        user.role = User.Role.ADMIN
        user.is_staff = True
        user.is_active = True
        user.email_verified_at = user.email_verified_at or timezone.now()
        user.set_password(opts["password"])
        user.save()
        verb = "Created" if created else "Updated"
        self.stdout.write(self.style.SUCCESS(f"{verb} admin user {user.email}"))
