import re

from rest_framework import serializers

from .models import Movement, Pallet, Shuttle

PALLET_NUMBER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,31}$")
BARCODE_RE = re.compile(r"^[A-Za-z0-9]{4,64}$")
LOCATION_RE = re.compile(r"^[A-Ea-e][1-5]$")
MAX_QUANTITY = 100_000


def _username(user):
    return user.username if user else None


class PalletSerializer(serializers.ModelSerializer):
    location = serializers.SerializerMethodField()
    loaded_by = serializers.SerializerMethodField()
    unloaded_by = serializers.SerializerMethodField()

    class Meta:
        model = Pallet
        fields = (
            "id",
            "pallet_number",
            "barcode",
            "product_name",
            "quantity",
            "status",
            "location",
            "last_location_code",
            "loaded_at",
            "loaded_by",
            "unloaded_at",
            "unloaded_by",
        )

    def get_location(self, obj):
        return obj.location.code if obj.location_id else None

    def get_loaded_by(self, obj):
        return _username(obj.loaded_by)

    def get_unloaded_by(self, obj):
        return _username(obj.unloaded_by)


class LoadSerializer(serializers.Serializer):
    pallet_number = serializers.CharField(max_length=32)
    barcode = serializers.CharField(max_length=64)
    product_name = serializers.CharField(max_length=120)
    quantity = serializers.IntegerField(min_value=1, max_value=MAX_QUANTITY)
    location = serializers.CharField(max_length=2)

    def validate_pallet_number(self, value):
        value = value.strip().upper()
        if not PALLET_NUMBER_RE.match(value):
            raise serializers.ValidationError(
                "Pallet number must be 1-32 letters, digits or hyphens, starting with a letter or digit."
            )
        return value

    def validate_barcode(self, value):
        value = value.strip()
        if not BARCODE_RE.match(value):
            raise serializers.ValidationError("Barcode must be 4-64 letters or digits (no spaces or symbols).")
        return value

    def validate_product_name(self, value):
        value = " ".join(value.split())
        if len(value) < 2:
            raise serializers.ValidationError("Product name must be at least 2 characters.")
        return value

    def validate_location(self, value):
        value = value.strip().upper()
        if not LOCATION_RE.match(value):
            raise serializers.ValidationError("Location must be A1-E5, e.g. B3.")
        if value == "A1":
            raise serializers.ValidationError("A1 is the transfer point and cannot store pallets.")
        return value


class UnloadSerializer(serializers.Serializer):
    location = serializers.CharField(max_length=2)
    pallet_id = serializers.IntegerField(required=False, min_value=1)

    def validate_location(self, value):
        value = value.strip().upper()
        if not LOCATION_RE.match(value):
            raise serializers.ValidationError("Location must be A1-E5, e.g. B3.")
        return value


class MovementSerializer(serializers.ModelSerializer):
    pallet_number = serializers.CharField(source="pallet.pallet_number")
    product_name = serializers.CharField(source="pallet.product_name")
    quantity = serializers.IntegerField(source="pallet.quantity")
    performed_by = serializers.SerializerMethodField()

    class Meta:
        model = Movement
        fields = (
            "id", "kind", "pallet_number", "product_name", "quantity", "location_code", "performed_by", "performed_at",
        )

    def get_performed_by(self, obj):
        return _username(obj.performed_by)


class ShuttleSerializer(serializers.ModelSerializer):
    class Meta:
        model = Shuttle
        fields = (
            "identifier",
            "status",
            "battery_percent",
            "current_location_code",
            "last_task",
            "last_task_at",
            "updated_at",
        )


class HoldSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    location = serializers.CharField(source="location.code")
    reason = serializers.CharField()
    placed_by = serializers.SerializerMethodField()
    placed_at = serializers.DateTimeField()
    released_by = serializers.SerializerMethodField()
    released_at = serializers.DateTimeField(allow_null=True)
    is_active = serializers.BooleanField()

    def get_placed_by(self, obj):
        return _username(obj.placed_by)

    def get_released_by(self, obj):
        return _username(obj.released_by)


class HoldCreateSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=200)

    def validate_reason(self, value):
        value = " ".join(value.split())
        if len(value) < 3:
            raise serializers.ValidationError("Give a reason of at least 3 characters.")
        return value
