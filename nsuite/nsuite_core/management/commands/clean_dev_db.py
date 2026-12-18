from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

LOCAL_HOSTS = {"", "localhost", "127.0.0.1", "::1"}


class Command(BaseCommand):
    help = (
        "Reset the local development PostgreSQL database. "
        "By default truncates all data (preserving migrations); "
        "use --recreate-schema to drop/recreate the public schema and re-run migrations."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--yes",
            "--no-input",
            action="store_true",
            dest="yes",
            help="Skip the interactive confirmation prompt.",
        )
        parser.add_argument(
            "--recreate-schema",
            action="store_true",
            help="Drop and recreate the PostgreSQL 'public' schema, then run migrate.",
        )
        parser.add_argument(
            "--allow-remote",
            action="store_true",
            help="Allow running against a non-local DB_HOST.",
        )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("clean_dev_db can only run when DEBUG=True.")

        if connection.vendor != "postgresql":
            raise CommandError(
                f"clean_dev_db only supports PostgreSQL (current backend: {connection.vendor!r})."
            )

        db_settings = connection.settings_dict
        db_name = db_settings.get("NAME") or "(unknown)"
        db_host = (db_settings.get("HOST") or "").strip()
        db_port = db_settings.get("PORT") or "5432"

        if not options["allow_remote"] and db_host.lower() not in LOCAL_HOSTS:
            raise CommandError(
                f"Refusing to clean non-local database host {db_host!r}. "
                "Pass --allow-remote if this is intentional."
            )

        recreate_schema = options["recreate_schema"]
        action_desc = (
            "DROP and RECREATE schema 'public' and re-run migrations"
            if recreate_schema
            else "TRUNCATE all tables (preserving migrations)"
        )

        if not options["yes"]:
            target_host = db_host or "localhost"
            self.stdout.write(
                self.style.WARNING(
                    f"Target database: {db_name} ({target_host}:{db_port})\n"
                    f"Action: {action_desc}\n"
                    "This will permanently delete all data in this database."
                )
            )
            answer = input("Continue? [y/N]: ").strip().lower()
            if answer not in {"y", "yes"}:
                self.stdout.write("Aborted.")
                return

        if recreate_schema:
            self.stdout.write("Dropping and recreating 'public' schema...")
            with connection.cursor() as cursor:
                cursor.execute("DROP SCHEMA public CASCADE;")
                cursor.execute("CREATE SCHEMA public;")
            self.stdout.write("Running migrations...")
            call_command("migrate", interactive=False, stdout=self.stdout, stderr=self.stderr)
        else:
            self.stdout.write("Flushing database tables...")
            call_command("flush", interactive=False, stdout=self.stdout, stderr=self.stderr)

        self.stdout.write(
            self.style.SUCCESS(
                f"Development database '{db_name}' cleaned successfully. "
                "Run 'python manage.py createsuperuser' if you need a new admin user."
            )
        )
