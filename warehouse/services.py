"""Stock operations. All state changes go through these functions."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from .models import STORAGE_CAPACITY, TRANSFER_POINT, Location, LocationHold, Movement, Pallet, Shuttle


class OperationError(Exception):
    """Business rule violation. `status` is the HTTP status to return."""

    def __init__(self, message: str, code: str, status: int = 409, field: str | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.field = field


@dataclass
class LoadRequest:
    pallet_number: str
    barcode: str
    product_name: str
    quantity: int
    location_code: str


def _update_shuttle(task: str, at: datetime) -> None:
    # Operations complete immediately, so the shuttle ends back at A1 and idle.
    Shuttle.objects.filter().update(
        last_task=task[:120], last_task_at=at, current_location_code=TRANSFER_POINT, status=Shuttle.Status.IDLE
    )


def _check_shuttle_available() -> None:
    shuttle = Shuttle.objects.first()
    if shuttle and shuttle.status in (Shuttle.Status.OFFLINE, Shuttle.Status.MAINTENANCE):
        raise OperationError(
            f"Shuttle {shuttle.identifier} is {shuttle.get_status_display().lower()}; stock operations are paused.",
            "shuttle_unavailable",
            status=409,
        )


def active_hold(location: Location) -> LocationHold | None:
    return LocationHold.objects.filter(location=location, released_at__isnull=True).first()


def _check_not_on_hold(location: Location) -> None:
    hold = active_hold(location)
    if hold:
        raise OperationError(
            f"Location {location.code} is on hold ({hold.reason}). Release the hold first.",
            "location_on_hold",
            409,
            "location",
        )


def place_hold(location_code: str, reason: str, user) -> LocationHold:
    """Take an empty storage location out of use."""
    code = location_code.strip().upper()
    with transaction.atomic():
        try:
            location = Location.objects.select_for_update().get(code=code)
        except Location.DoesNotExist:
            raise OperationError(f"Location {code} does not exist.", "invalid_location", 400, "location")
        if not location.is_storage:
            raise OperationError("A1 is the transfer point and cannot be put on hold.", "invalid_location", 400, "location")
        if active_hold(location):
            raise OperationError(f"Location {code} is already on hold.", "already_on_hold", 409)
        if Pallet.objects.filter(location=location, status=Pallet.Status.IN_STOCK).exists():
            raise OperationError(
                f"Location {code} holds a pallet. Unload it before putting the location on hold.",
                "location_occupied",
                409,
            )
        try:
            with transaction.atomic():
                return LocationHold.objects.create(location=location, reason=reason, placed_by=user)
        except IntegrityError:
            raise OperationError(f"Location {code} is already on hold.", "already_on_hold", 409)


def release_hold(location_code: str, user) -> LocationHold:
    code = location_code.strip().upper()
    with transaction.atomic():
        try:
            location = Location.objects.select_for_update().get(code=code)
        except Location.DoesNotExist:
            raise OperationError(f"Location {code} does not exist.", "invalid_location", 400, "location")
        hold = active_hold(location)
        if hold is None:
            raise OperationError(f"Location {code} is not on hold.", "not_on_hold", 409)
        hold.released_at = timezone.now()
        hold.released_by = user
        hold.save()
        return hold


def load_pallet(req: LoadRequest, user) -> Pallet:
    """Palletize at A1 and transfer to a free storage location."""
    code = req.location_code.strip().upper()
    if code == TRANSFER_POINT:
        raise OperationError("A1 is the transfer point and cannot store pallets.", "invalid_location", 400, "location")

    with transaction.atomic():
        _check_shuttle_available()
        try:
            # Lock the location row so concurrent loads to the same slot serialize.
            location = Location.objects.select_for_update().get(code=code)
        except Location.DoesNotExist:
            raise OperationError(f"Location {code} does not exist.", "invalid_location", 400, "location")
        if not location.is_storage:
            raise OperationError(f"{code} is not a storage location.", "invalid_location", 400, "location")
        _check_not_on_hold(location)

        if Pallet.objects.filter(location=location, status=Pallet.Status.IN_STOCK).exists():
            raise OperationError(f"Location {code} is already occupied.", "location_occupied", 409, "location")
        if Pallet.objects.filter(pallet_number__iexact=req.pallet_number, status=Pallet.Status.IN_STOCK).exists():
            raise OperationError(
                f"Pallet {req.pallet_number} is already in the warehouse.", "duplicate_pallet", 409, "pallet_number"
            )
        if Pallet.objects.filter(barcode=req.barcode, status=Pallet.Status.IN_STOCK).exists():
            raise OperationError(
                f"Barcode {req.barcode} is already on a pallet in the warehouse.", "duplicate_barcode", 409, "barcode"
            )

        now = timezone.now()
        try:
            with transaction.atomic():
                pallet = Pallet.objects.create(
                    pallet_number=req.pallet_number,
                    barcode=req.barcode,
                    product_name=req.product_name,
                    quantity=req.quantity,
                    location=location,
                    last_location_code=location.code,
                    loaded_at=now,
                    loaded_by=user,
                )
        except IntegrityError:
            # Lost a race that slipped past the checks above.
            raise OperationError(
                "The warehouse changed while you were submitting. Refresh and try again.", "conflict", 409
            )
        Movement.objects.create(
            kind=Movement.Kind.LOAD, pallet=pallet, location_code=location.code, performed_by=user, performed_at=now
        )
        _update_shuttle(f"Loaded {pallet.pallet_number} A1 → {location.code}", now)
    return pallet


def unload_pallet(location_code: str, user, expected_pallet_id: int | None = None) -> Pallet:
    """Return the pallet in `location_code` to A1; it leaves warehouse stock."""
    code = location_code.strip().upper()
    with transaction.atomic():
        _check_shuttle_available()
        try:
            location = Location.objects.select_for_update().get(code=code)
        except Location.DoesNotExist:
            raise OperationError(f"Location {code} does not exist.", "invalid_location", 400, "location")
        if not location.is_storage:
            raise OperationError("A1 is the transfer point; there is nothing stored there.", "invalid_location", 400)
        _check_not_on_hold(location)

        pallet = Pallet.objects.filter(location=location, status=Pallet.Status.IN_STOCK).first()
        if pallet is None:
            raise OperationError(f"Location {code} is already empty.", "location_empty", 409)
        # Guard against acting on a stale screen: the user confirmed a specific pallet.
        if expected_pallet_id is not None and pallet.pk != expected_pallet_id:
            raise OperationError(
                f"Location {code} now holds a different pallet ({pallet.pallet_number}). Review and try again.",
                "stale_state",
                409,
            )

        now = timezone.now()
        pallet.status = Pallet.Status.UNLOADED
        pallet.location = None
        pallet.unloaded_at = now
        pallet.unloaded_by = user
        pallet.save()
        Movement.objects.create(
            kind=Movement.Kind.UNLOAD, pallet=pallet, location_code=code, performed_by=user, performed_at=now
        )
        _update_shuttle(f"Unloaded {pallet.pallet_number} {code} → A1", now)
    return pallet


# --- Occupancy history -------------------------------------------------------

def occupied_at(moment: datetime) -> int:
    """Number of pallets in storage at an instant, derived from pallet lifetimes."""
    return Pallet.objects.filter(loaded_at__lte=moment).filter(Q(unloaded_at__isnull=True) | Q(unloaded_at__gt=moment)).count()


def on_hold_at(moment: datetime) -> int:
    """Number of storage locations on hold at an instant."""
    return (
        LocationHold.objects.filter(placed_at__lte=moment)
        .filter(Q(released_at__isnull=True) | Q(released_at__gt=moment))
        .count()
    )


def daily_history(days: int = 7, today: date | None = None) -> list[dict]:
    """Occupancy for the last `days` calendar days (oldest first).

    Past days: occupancy at the end of that day (23:59:59.999999 in
    WMS_TIME_ZONE). Today: the live current value. Also reports the peak
    occupancy reached during the day and the number of loads/unloads.
    """
    tz = timezone.get_current_timezone()
    now = timezone.now()
    actual_today = timezone.localdate(now)
    today = today or actual_today
    result = []
    for offset in range(days - 1, -1, -1):
        day = today - timedelta(days=offset)
        start = timezone.make_aware(datetime.combine(day, time.min), tz)
        end = start + timedelta(days=1) - timedelta(microseconds=1)
        is_today = day == actual_today
        point = now if is_today else end
        occupied = occupied_at(point)
        on_hold = on_hold_at(point)

        moves = list(
            Movement.objects.filter(performed_at__gte=start, performed_at__lte=point)
            .order_by("performed_at", "id")
            .values_list("kind", flat=True)
        )
        running = occupied_at(start - timedelta(microseconds=1))
        peak = running
        for kind in moves:
            running += 1 if kind == Movement.Kind.LOAD else -1
            peak = max(peak, running)
        result.append(
            {
                "date": day.isoformat(),
                "occupied": occupied,
                "on_hold": on_hold,
                "free": STORAGE_CAPACITY - occupied - on_hold,
                "peak_occupied": max(peak, occupied),
                "loads": moves.count(Movement.Kind.LOAD),
                "unloads": moves.count(Movement.Kind.UNLOAD),
                "is_live": is_today,
            }
        )
    return result
