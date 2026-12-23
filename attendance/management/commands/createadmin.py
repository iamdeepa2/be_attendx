import getpass

from django.core.management.base import BaseCommand, CommandError

from attendance.auth import hash_password
from attendance.models import Admin


class Command(BaseCommand):
    help = "Create an AttendX admin account, or reset an existing admin's password."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)
        parser.add_argument("--name", default="Administrator")
        parser.add_argument(
            "--password",
            help="Password to set. Omit it to be prompted (recommended).",
        )

    def handle(self, *args, email, name, password, **options):
        if not password:
            password = getpass.getpass("Password: ")
            if password != getpass.getpass("Password (again): "):
                raise CommandError("Passwords do not match.")
        if len(password) < 6:
            raise CommandError("Use at least 6 characters.")

        admin, created = Admin.objects.get_or_create(
            email=email, defaults={"name": name, "password": hash_password(password)}
        )
        if not created:
            admin.password = hash_password(password)
            admin.save(update_fields=["password"])
        verb = "Created" if created else "Updated password for"
        self.stdout.write(self.style.SUCCESS(f"{verb} admin {admin.email}."))
