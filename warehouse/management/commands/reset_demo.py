"""Destructive reset for an explicitly selected SQLite evaluation database.

Deletes all pallets and movements, then re-runs seed_demo. User accounts are
kept. Refuses to run unless --database matches the active SQLite file and
--yes-delete-warehouse-data is passed. Never runs against PostgreSQL.
"""
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from warehouse.models import Movement, Pallet, Shuttle


class Command(BaseCommand):
    help = "DESTRUCTIVE: wipe warehouse stock/history in the named SQLite DB and reseed."

    def add_arguments(self, parser):
        parser.add_argument("--database", required=True, help="Path of the SQLite file to reset (must match SQLITE_PATH).")
        parser.add_argument("--yes-delete-warehouse-data", action="store_true")

    def handle(self, *args, **opts):
        db = settings.DATABASES["default"]
        if db["ENGINE"] != "django.db.backends.sqlite3":
            raise CommandError("reset_demo only works on SQLite evaluation databases.")
        active = Path(str(db["NAME"])).resolve()
        if Path(opts["database"]).resolve() != active:
            raise CommandError(f"--database does not match the active database ({active}). Nothing changed.")
        if not opts["yes_delete_warehouse_data"]:
            raise CommandError("Pass --yes-delete-warehouse-data to confirm. Nothing changed.")
        with transaction.atomic():
            Movement.objects.all().delete()
            Pallet.objects.all().delete()
            Shuttle.objects.update(last_task="", last_task_at=None, status="idle")
        self.stdout.write(self.style.WARNING(f"Warehouse data deleted from {active}."))
        call_command("seed_demo")
