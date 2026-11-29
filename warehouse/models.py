from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

COLUMNS = "ABCDE"
ROWS = range(1, 6)
TRANSFER_POINT = "A1"
STORAGE_CAPACITY = len(COLUMNS) * len(ROWS) - 1  # 24


class Location(models.Model):
    class Kind(models.TextChoices):
        TRANSFER = "transfer", "Transfer point"
        STORAGE = "storage", "Storage"

    code = models.CharField(max_length=2, unique=True)
    column = models.CharField(max_length=1)
    row = models.PositiveSmallIntegerField()
    kind = models.CharField(max_length=10, choices=Kind.choices)

    class Meta:
        ordering = ("row", "column")

    def __str__(self) -> str:
        return self.code

    @property
    def is_storage(self) -> bool:
        return self.kind == self.Kind.STORAGE


class LocationHold(models.Model):
    """A storage location taken out of use (damage, inspection, cleaning...).

    Only empty storage locations can be put on hold, and a held location
    accepts no load/unload until released. Released holds are kept as history.
    """

    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="holds")
    reason = models.CharField(max_length=200)
    placed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    placed_at = models.DateTimeField(default=timezone.now)
    released_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    released_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-placed_at", "-id")
        constraints = [
            models.UniqueConstraint(
                fields=["location"], condition=Q(released_at__isnull=True), name="one_active_hold_per_location"
            ),
        ]

    @property
    def is_active(self) -> bool:
        return self.released_at is None


class Pallet(models.Model):
    """A pallet record. Unloaded pallets are kept (status=unloaded) as history."""

    class Status(models.TextChoices):
        IN_STOCK = "in_stock", "In stock"
        UNLOADED = "unloaded", "Unloaded"

    pallet_number = models.CharField(max_length=32)
    barcode = models.CharField(max_length=64)
    product_name = models.CharField(max_length=120)
    quantity = models.PositiveIntegerField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.IN_STOCK)
    location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.PROTECT, related_name="pallets")
    # Last storage location, kept after unload for audit purposes.
    last_location_code = models.CharField(max_length=2, blank=True)
    loaded_at = models.DateTimeField(default=timezone.now)
    loaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    unloaded_at = models.DateTimeField(null=True, blank=True)
    unloaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ("-loaded_at",)
        constraints = [
            # One pallet per storage location (enforced by the database, so a
            # race between two sessions cannot double-book a location).
            models.UniqueConstraint(
                fields=["location"], condition=Q(status="in_stock"), name="one_pallet_per_location"
            ),
            # Pallet numbers and barcodes are unique among pallets in stock.
            # They may be reused once the earlier pallet has left the warehouse.
            models.UniqueConstraint(
                fields=["pallet_number"], condition=Q(status="in_stock"), name="unique_in_stock_pallet_number"
            ),
            models.UniqueConstraint(
                fields=["barcode"], condition=Q(status="in_stock"), name="unique_in_stock_barcode"
            ),
            models.CheckConstraint(
                condition=(Q(status="in_stock", location__isnull=False) | Q(status="unloaded", location__isnull=True)),
                name="in_stock_has_location",
            ),
            models.CheckConstraint(condition=Q(quantity__gte=1), name="quantity_positive"),
        ]
        indexes = [models.Index(fields=["status"]), models.Index(fields=["loaded_at", "unloaded_at"])]

    def __str__(self) -> str:
        return f"{self.pallet_number} @ {self.location or self.last_location_code}"


class Movement(models.Model):
    """Append-only operation log."""

    class Kind(models.TextChoices):
        LOAD = "load", "Load"
        UNLOAD = "unload", "Unload"

    kind = models.CharField(max_length=6, choices=Kind.choices)
    pallet = models.ForeignKey(Pallet, on_delete=models.PROTECT, related_name="movements")
    location_code = models.CharField(max_length=2)
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    performed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("-performed_at", "-id")


class Shuttle(models.Model):
    class Status(models.TextChoices):
        IDLE = "idle", "Idle"
        BUSY = "busy", "Busy"
        CHARGING = "charging", "Charging"
        MAINTENANCE = "maintenance", "Maintenance"
        OFFLINE = "offline", "Offline"

    identifier = models.CharField(max_length=32, unique=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.IDLE)
    battery_percent = models.PositiveSmallIntegerField(default=100)
    current_location_code = models.CharField(max_length=2, default=TRANSFER_POINT)
    last_task = models.CharField(max_length=120, blank=True)
    last_task_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(battery_percent__lte=100), name="battery_max_100"),
        ]

    def __str__(self) -> str:
        return self.identifier
