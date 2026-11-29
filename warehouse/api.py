from collections import Counter
from datetime import datetime, time, timedelta

from django.db import connection
from django.db.models import Q
from django.http import JsonResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import CanOperateStock, CanViewDashboard

from .models import STORAGE_CAPACITY, TRANSFER_POINT, Location, LocationHold, Movement, Pallet, Shuttle
from .serializers import (
    HoldCreateSerializer,
    HoldSerializer,
    LoadSerializer,
    MovementSerializer,
    PalletSerializer,
    ShuttleSerializer,
    UnloadSerializer,
)
from .services import (
    LoadRequest,
    OperationError,
    daily_history,
    load_pallet,
    place_hold,
    release_hold,
    unload_pallet,
)


def health(request):
    """Unauthenticated readiness probe: OK once the DB answers and the grid exists."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        ready = Location.objects.count() == 25
    except Exception:  # pragma: no cover - DB down
        return JsonResponse({"status": "unavailable"}, status=503)
    if not ready:
        return JsonResponse({"status": "starting", "detail": "Run migrations."}, status=503)
    return JsonResponse({"status": "ok"})


def operation_error_response(exc: OperationError) -> Response:
    body = {"detail": exc.message, "code": exc.code}
    if exc.field:
        body["errors"] = {exc.field: [exc.message]}
    return Response(body, status=exc.status)


def warehouse_state() -> dict:
    pallets = {
        p.location_id: p
        for p in Pallet.objects.filter(status=Pallet.Status.IN_STOCK).select_related("location", "loaded_by")
    }
    holds = {
        h.location_id: h
        for h in LocationHold.objects.filter(released_at__isnull=True).select_related("location", "placed_by")
    }
    locations = []
    for loc in Location.objects.all():
        pallet = pallets.get(loc.id)
        hold = holds.get(loc.id)
        if loc.kind == Location.Kind.TRANSFER:
            state = "transfer"
        elif hold:
            state = "on_hold"
        elif pallet:
            state = "occupied"
        else:
            state = "free"
        locations.append(
            {
                "code": loc.code,
                "row": loc.row,
                "column": loc.column,
                "kind": loc.kind,
                "state": state,
                "occupied": pallet is not None,
                "pallet": PalletSerializer(pallet).data if pallet else None,
                "hold": HoldSerializer(hold).data if hold else None,
            }
        )
    occupied = len(pallets)
    on_hold = len(holds)
    last = Movement.objects.order_by("-performed_at", "-id").values_list("id", flat=True).first()
    return {
        "locations": locations,
        "summary": {
            "capacity": STORAGE_CAPACITY,
            "occupied": occupied,
            "on_hold": on_hold,
            "free": STORAGE_CAPACITY - occupied - on_hold,
        },
        "transfer_point": TRANSFER_POINT,
        "last_movement_id": last,
        "generated_at": timezone.now(),
    }


class WarehouseView(APIView):
    """Full floor state. All authenticated roles."""

    def get(self, request):
        return Response(warehouse_state())


def _parse_day(value: str, param: str):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError({param: ["Use YYYY-MM-DD."]})


def _date_range(params, from_key: str, to_key: str):
    """Inclusive local-day range -> (aware start, aware end) or None for each side."""
    tz = timezone.get_current_timezone()
    start = end = None
    if params.get(from_key):
        start = timezone.make_aware(datetime.combine(_parse_day(params[from_key], from_key), time.min), tz)
    if params.get(to_key):
        end = timezone.make_aware(datetime.combine(_parse_day(params[to_key], to_key), time.min), tz) + timedelta(days=1)
    if start and end and start >= end:
        raise ValidationError({to_key: ["End date must be on or after the start date."]})
    return start, end


def _limit(params, default: int, maximum: int) -> int:
    try:
        return max(1, min(int(params.get("limit", default)), maximum))
    except ValueError:
        return default


class PalletListView(APIView):
    """Inspection list. Filters: status (in_stock|unloaded|all), search, location,
    loaded_from / loaded_to (YYYY-MM-DD, inclusive), limit."""

    def get(self, request):
        p = request.query_params
        qs = Pallet.objects.select_related("location", "loaded_by", "unloaded_by")
        status_filter = p.get("status", "in_stock")
        if status_filter in (Pallet.Status.IN_STOCK, Pallet.Status.UNLOADED):
            qs = qs.filter(status=status_filter)
        search = p.get("search", "").strip()
        if search:
            qs = qs.filter(
                Q(pallet_number__icontains=search)
                | Q(barcode__icontains=search)
                | Q(product_name__icontains=search)
                | Q(last_location_code__iexact=search)
            )
        if p.get("location"):
            qs = qs.filter(last_location_code__iexact=p["location"].strip())
        start, end = _date_range(p, "loaded_from", "loaded_to")
        if start:
            qs = qs.filter(loaded_at__gte=start)
        if end:
            qs = qs.filter(loaded_at__lt=end)
        qs = qs.order_by("last_location_code", "-loaded_at") if status_filter == "in_stock" else qs.order_by("-loaded_at")
        return Response(PalletSerializer(qs[: _limit(p, 200, 500)], many=True).data)


class PalletDetailView(APIView):
    def get(self, request, pk: int):
        try:
            pallet = Pallet.objects.select_related("location", "loaded_by", "unloaded_by").get(pk=pk)
        except Pallet.DoesNotExist:
            raise NotFound("Pallet not found.")
        data = PalletSerializer(pallet).data
        data["movements"] = MovementSerializer(pallet.movements.select_related("performed_by", "pallet"), many=True).data
        return Response(data)


class LoadView(APIView):
    permission_classes = [CanOperateStock]

    def post(self, request):
        serializer = LoadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        try:
            pallet = load_pallet(
                LoadRequest(d["pallet_number"], d["barcode"], d["product_name"], d["quantity"], d["location"]),
                request.user,
            )
        except OperationError as exc:
            return operation_error_response(exc)
        return Response(
            {
                "detail": f"Pallet {pallet.pallet_number} loaded to {pallet.location.code}.",
                "pallet": PalletSerializer(pallet).data,
                "warehouse": warehouse_state(),
            },
            status=status.HTTP_201_CREATED,
        )


class UnloadView(APIView):
    permission_classes = [CanOperateStock]

    def post(self, request):
        serializer = UnloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        try:
            pallet = unload_pallet(d["location"], request.user, d.get("pallet_id"))
        except OperationError as exc:
            return operation_error_response(exc)
        return Response(
            {
                "detail": f"Pallet {pallet.pallet_number} unloaded from {pallet.last_location_code} to A1 and removed from stock.",
                "pallet": PalletSerializer(pallet).data,
                "warehouse": warehouse_state(),
            }
        )


class MovementListView(APIView):
    """Operation log. Filters: kind (load|unload), search (pallet/product/barcode),
    user, location, date_from / date_to (YYYY-MM-DD, inclusive), limit."""

    def get(self, request):
        p = request.query_params
        qs = Movement.objects.select_related("pallet", "performed_by")
        if p.get("kind") in (Movement.Kind.LOAD, Movement.Kind.UNLOAD):
            qs = qs.filter(kind=p["kind"])
        search = p.get("search", "").strip()
        if search:
            qs = qs.filter(
                Q(pallet__pallet_number__icontains=search)
                | Q(pallet__product_name__icontains=search)
                | Q(pallet__barcode__icontains=search)
            )
        if p.get("user", "").strip():
            qs = qs.filter(performed_by__username__icontains=p["user"].strip())
        if p.get("location"):
            qs = qs.filter(location_code__iexact=p["location"].strip())
        start, end = _date_range(p, "date_from", "date_to")
        if start:
            qs = qs.filter(performed_at__gte=start)
        if end:
            qs = qs.filter(performed_at__lt=end)
        return Response(MovementSerializer(qs[: _limit(p, 25, 500)], many=True).data)


class HoldListView(APIView):
    """Location holds, newest first. ?active=true for current holds only."""

    def get(self, request):
        qs = LocationHold.objects.select_related("location", "placed_by", "released_by")
        if request.query_params.get("active") == "true":
            qs = qs.filter(released_at__isnull=True)
        return Response(HoldSerializer(qs[: _limit(request.query_params, 50, 200)], many=True).data)


class HoldView(APIView):
    """POST places a hold (reason required); DELETE releases it."""

    permission_classes = [CanOperateStock]

    def post(self, request, code: str):
        serializer = HoldCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            hold = place_hold(code, serializer.validated_data["reason"], request.user)
        except OperationError as exc:
            return operation_error_response(exc)
        return Response(
            {
                "detail": f"Location {hold.location.code} is on hold.",
                "hold": HoldSerializer(hold).data,
                "warehouse": warehouse_state(),
            },
            status=status.HTTP_201_CREATED,
        )

    def delete(self, request, code: str):
        try:
            hold = release_hold(code, request.user)
        except OperationError as exc:
            return operation_error_response(exc)
        return Response(
            {
                "detail": f"Location {hold.location.code} is available again.",
                "hold": HoldSerializer(hold).data,
                "warehouse": warehouse_state(),
            }
        )


class ShuttleView(APIView):
    def get(self, request):
        shuttle = Shuttle.objects.first()
        if shuttle is None:
            raise NotFound("No shuttle is configured. Run migrations.")
        return Response(ShuttleSerializer(shuttle).data)


class OccupancyHistoryView(APIView):
    """Seven (or `days`) days of occupancy ending on `end` (YYYY-MM-DD, default today).

    Lets the dashboard page back week by week. `earliest` is the first day with any
    recorded activity, so the UI knows when to stop paging back.
    """

    permission_classes = [CanViewDashboard]

    def get(self, request):
        today = timezone.localdate()
        end = _parse_day(request.query_params["end"], "end") if request.query_params.get("end") else today
        end = min(end, today)
        try:
            days = max(1, min(int(request.query_params.get("days", 7)), 31))
        except ValueError:
            days = 7
        first_load = Pallet.objects.order_by("loaded_at").values_list("loaded_at", flat=True).first()
        first_hold = LocationHold.objects.order_by("placed_at").values_list("placed_at", flat=True).first()
        firsts = [timezone.localdate(t) for t in (first_load, first_hold) if t]
        return Response(
            {
                "end": end.isoformat(),
                "days": days,
                "today": today.isoformat(),
                "earliest": min(firsts).isoformat() if firsts else today.isoformat(),
                "capacity": STORAGE_CAPACITY,
                "history": daily_history(days, today=end),
            }
        )


class DashboardView(APIView):
    permission_classes = [CanViewDashboard]

    def get(self, request):
        in_stock = list(Pallet.objects.filter(status=Pallet.Status.IN_STOCK).select_related("location"))
        occupied = len(in_stock)
        active_holds = list(
            LocationHold.objects.filter(released_at__isnull=True).select_related("location", "placed_by")
        )
        on_hold = len(active_holds)
        row_counts = Counter(p.location.row for p in in_stock)
        col_counts = Counter(p.location.column for p in in_stock)
        products = Counter()
        for p in in_stock:
            products[p.product_name] += p.quantity
        now = timezone.now()
        oldest = sorted(in_stock, key=lambda p: p.loaded_at)[:5]
        return Response(
            {
                "current": {
                    "capacity": STORAGE_CAPACITY,
                    "occupied": occupied,
                    "on_hold": on_hold,
                    "free": STORAGE_CAPACITY - occupied - on_hold,
                    "utilization_percent": round(occupied * 100 / STORAGE_CAPACITY, 1),
                    "total_units": sum(p.quantity for p in in_stock),
                    "distinct_products": len(products),
                    "generated_at": now,
                },
                "history": daily_history(7),
                "history_definition": (
                    "Each past day shows storage occupancy at the end of that day "
                    f"(23:59:59, {timezone.get_current_timezone_name()}), reconstructed from pallet load/unload "
                    "timestamps; on hold counts locations with an active hold at that moment. Today's bar is the "
                    "live current value. Occupied + on hold + free = 24 storage locations (A1 is the transfer "
                    "point and never counted)."
                ),
                # Rows 1-5; row 1 has 4 storage slots because A1 is the transfer point.
                "by_row": [
                    {"row": r, "occupied": row_counts.get(r, 0), "capacity": 4 if r == 1 else 5} for r in range(1, 6)
                ],
                "by_column": [
                    {"column": c, "occupied": col_counts.get(c, 0), "capacity": 4 if c == "A" else 5} for c in "ABCDE"
                ],
                "active_holds": HoldSerializer(active_holds, many=True).data,
                "top_products": [{"product_name": n, "quantity": q} for n, q in products.most_common(5)],
                "oldest_pallets": [
                    {**PalletSerializer(p).data, "days_in_storage": (now - p.loaded_at).days} for p in oldest
                ],
                "recent_movements": MovementSerializer(
                    Movement.objects.select_related("pallet", "performed_by")[:10], many=True
                ).data,
            }
        )
