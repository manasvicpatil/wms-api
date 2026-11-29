"""Idempotent demo setup.

* Creates or updates the three demo accounts from EVAL_* environment
  variables (passwords are never hard-coded). Re-running updates the
  password/role of those accounts only.
* Seeds seven days of deterministic warehouse history **only if the
  warehouse has never been used** (no pallets at all). Existing data is
  never deleted or duplicated.
"""
import os
import random
from datetime import datetime, time, timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import Role, User
from warehouse.models import Location, LocationHold, Movement, Pallet, Shuttle

DEMO_ACCOUNTS = [
    (Role.ADMIN, "EVAL_ADMIN_USERNAME", "EVAL_ADMIN_PASSWORD", "demo_admin"),
    (Role.AUDITOR, "EVAL_AUDITOR_USERNAME", "EVAL_AUDITOR_PASSWORD", "demo_auditor"),
    (Role.TECHNICIAN, "EVAL_TECHNICIAN_USERNAME", "EVAL_TECHNICIAN_PASSWORD", "demo_technician"),
]

PRODUCTS = [
    "Bottled Water 1L",
    "Rice 25kg Bags",
    "Laptop Chargers",
    "Office Chairs",
    "Detergent 5L",
    "Canned Tomatoes",
    "Printer Paper A4",
    "LED Bulbs 9W",
    "Cooking Oil 15L",
    "Cotton T-Shirts",
    "Steel Bolts M8",
    "Tea 500g Packs",
]

RNG_SEED = 20261201
HISTORY_DAYS = 7


class Command(BaseCommand):
    help = "Create/update demo accounts from EVAL_* env vars and seed demo warehouse history once."

    def add_arguments(self, parser):
        parser.add_argument("--skip-history", action="store_true", help="Only create/update demo accounts.")

    def handle(self, *args, **options):
        self.seed_accounts()
        if not options["skip_history"]:
            self.seed_history()

    # -- accounts ---------------------------------------------------------
    def seed_accounts(self):
        for role, user_var, pass_var, default_username in DEMO_ACCOUNTS:
            username = (os.environ.get(user_var) or default_username).strip()
            password = os.environ.get(pass_var)
            if not password:
                self.stdout.write(self.style.WARNING(f"{pass_var} not set; skipping {username}."))
                continue
            if any(c.isspace() for c in password) or not 12 <= len(password) <= 128:
                self.stdout.write(self.style.WARNING(f"{pass_var} must be 12-128 chars without whitespace; using it anyway."))
            user, created = User.objects.get_or_create(username=username, defaults={"role": role})
            user.role = role
            user.is_active = True
            # Demo passwords are supplied by the evaluator; Django's strength
            # validators are intentionally not applied here.
            user.set_password(password)
            user.save()
            self.stdout.write(f"{'Created' if created else 'Updated'} {role} account '{username}'.")

    # -- history ----------------------------------------------------------
    @transaction.atomic
    def seed_history(self):
        if Pallet.objects.exists():
            self.stdout.write("Warehouse already has pallet records; history seed skipped (no data changed).")
            return

        rng = random.Random(RNG_SEED)
        tz = timezone.get_current_timezone()
        today = timezone.localdate()
        technician = User.objects.filter(role=Role.TECHNICIAN, is_active=True).order_by("id").first()
        storage = list(Location.objects.filter(kind=Location.Kind.STORAGE).order_by("row", "column"))
        free = list(storage)
        rng.shuffle(free)
        occupied: dict[str, Pallet] = {}
        counter = 0
        events = 0

        def at(day, hour, minute):
            moment = timezone.make_aware(datetime.combine(day, time(hour, minute)), tz)
            return min(moment, timezone.now() - timedelta(minutes=1))

        def load(moment):
            nonlocal counter, events
            loc = free.pop()
            counter += 1
            pallet = Pallet.objects.create(
                pallet_number=f"PLT-{counter:04d}",
                barcode=f"890{RNG_SEED % 10000:04d}{counter:06d}",
                product_name=rng.choice(PRODUCTS),
                quantity=rng.randint(10, 480),
                location=loc,
                last_location_code=loc.code,
                loaded_at=moment,
                loaded_by=technician,
            )
            Movement.objects.create(kind="load", pallet=pallet, location_code=loc.code, performed_by=technician, performed_at=moment)
            occupied[loc.code] = pallet
            events += 1

        def unload(moment):
            nonlocal events
            code = rng.choice(sorted(occupied))
            pallet = occupied.pop(code)
            pallet.status = Pallet.Status.UNLOADED
            pallet.location = None
            pallet.unloaded_at = moment
            pallet.unloaded_by = technician
            pallet.save()
            Movement.objects.create(kind="unload", pallet=pallet, location_code=code, performed_by=technician, performed_at=moment)
            free.insert(0, Location.objects.get(code=code))
            events += 1

        # Opening stock the day before the chart window starts.
        start_day = today - timedelta(days=HISTORY_DAYS)
        for i in range(9):
            load(at(start_day, 8, 5 * i))

        # Target end-of-day occupancy per day, so the chart has a visible shape.
        targets = [11, 14, 12, 16, 18, 15, 13]  # today-6 .. today
        for idx, target in enumerate(targets):
            day = today - timedelta(days=HISTORY_DAYS - 1 - idx)
            minute = 0
            # A few unloads in the morning, loads in the afternoon.
            for _ in range(rng.randint(1, 3)):
                if occupied:
                    unload(at(day, 9, minute))
                    minute += 7
            while len(occupied) < target and free:
                load(at(day, 13, minute % 60))
                minute += 6
            while len(occupied) > target:
                unload(at(day, 16, minute % 60))
                minute += 5

        # Sample holds, each on a location that had no pallet for the whole hold
        # window: one finished earlier in the week and one still active.
        def aware(day, at):
            return timezone.make_aware(datetime.combine(day, at), tz)

        def free_during(loc, start, end):
            return not Pallet.objects.filter(last_location_code=loc.code, loaded_at__lt=end).filter(
                Q(unloaded_at__isnull=True) | Q(unloaded_at__gt=start)
            ).exists()

        now = timezone.now()
        samples = [
            ("Damaged upright beam, awaiting inspection", aware(today - timedelta(days=2), time(17, 30)), None),
            ("Sprinkler maintenance above bay", aware(today - timedelta(days=5), time(9, 30)), aware(today - timedelta(days=4), time(16, 0))),
        ]
        taken = set()
        for reason, start, end in samples:
            for loc in reversed(storage):
                if loc.code in taken or not free_during(loc, start, end or now):
                    continue
                LocationHold.objects.create(
                    location=loc, reason=reason, placed_by=technician, placed_at=start,
                    released_by=technician if end else None, released_at=end,
                )
                taken.add(loc.code)
                break

        Shuttle.objects.update(last_task="Seeded demo history", last_task_at=timezone.now())
        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {counter} pallets / {events} movements; {len(occupied)} pallets now in stock; "
                f"{LocationHold.objects.filter(released_at__isnull=True).count()} location on hold."
            )
        )
