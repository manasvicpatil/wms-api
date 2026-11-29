from django.contrib import admin

from .models import Location, Movement, Pallet, Shuttle


@admin.register(Location)
class LocationAdmin(admin.ModelAdmin):
    list_display = ("code", "kind")


@admin.register(Pallet)
class PalletAdmin(admin.ModelAdmin):
    list_display = ("pallet_number", "product_name", "quantity", "status", "last_location_code", "loaded_at")
    list_filter = ("status",)
    search_fields = ("pallet_number", "barcode", "product_name")


@admin.register(Movement)
class MovementAdmin(admin.ModelAdmin):
    list_display = ("kind", "pallet", "location_code", "performed_by", "performed_at")


@admin.register(Shuttle)
class ShuttleAdmin(admin.ModelAdmin):
    list_display = ("identifier", "status", "battery_percent")
