from collections import Counter

from django.db import connection
from django.db.models import Q
from django.http import JsonResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import CanOperateStock, CanViewDashboard

from .models import STORAGE_CAPACITY, TRANSFER_POINT, Location, Movement, Pallet, Shuttle
from .serializers import LoadSerializer, MovementSerializer, PalletSerializer, ShuttleSerializer, UnloadSerializer
from .services import LoadRequest, OperationError, daily_history, load_pallet, unload_pallet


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
    locations = []
    for loc in Location.objects.all():
        pallet = pallets.get(loc.id)
        locations.append(
            {
                "code": loc.code,
                "row": loc.row,
                "column": loc.column,
                "kind": loc.kind,
                "occupied": pallet is not None,
                "pallet": PalletSerializer(pallet).data if pallet else None,
            }
        )
    occupied = len(pallets)
    last = Movement.objects.order_by("-performed_at", "-id").values_list("id", flat=True).first()
    return {
        "locations": locations,
        "summary": {"capacity": STORAGE_CAPACITY, "occupied": occupied, "free": STORAGE_CAPACITY - occupied},
        "transfer_point": TRANSFER_POINT,
        "last_movement_id": last,
        "generated_at": timezone.now(),
    }


class WarehouseView(APIView):
    """Full floor state. All authenticated roles."""

    def get(self, request):
        return Response(warehouse_state())


class PalletListView(APIView):
    def get(self, request):
        qs = Pallet.objects.select_related("location", "loaded_by", "unloaded_by")
        status_filter = request.query_params.get("status", "in_stock")
        if status_filter in (Pallet.Status.IN_STOCK, Pallet.Status.UNLOADED):
            qs = qs.filter(status=status_filter)
        search = request.query_params.get("search", "").strip()
        if search:
            qs = qs.filter(
                Q(pallet_number__icontains=search)
                | Q(barcode__icontains=search)
                | Q(product_name__icontains=search)
                | Q(last_location_code__iexact=search)
            )
        qs = qs.order_by("last_location_code" if status_filter == "in_stock" else "-unloaded_at")[:200]
        return Response(PalletSerializer(qs, many=True).data)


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
    def get(self, request):
        try:
            limit = max(1, min(int(request.query_params.get("limit", 25)), 200))
        except ValueError:
            limit = 25
        qs = Movement.objects.select_related("pallet", "performed_by")[:limit]
        return Response(MovementSerializer(qs, many=True).data)


class ShuttleView(APIView):
    def get(self, request):
        shuttle = Shuttle.objects.first()
        if shuttle is None:
            raise NotFound("No shuttle is configured. Run migrations.")
        return Response(ShuttleSerializer(shuttle).data)


class DashboardView(APIView):
    permission_classes = [CanViewDashboard]

    def get(self, request):
        in_stock = list(Pallet.objects.filter(status=Pallet.Status.IN_STOCK).select_related("location"))
        occupied = len(in_stock)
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
                    "free": STORAGE_CAPACITY - occupied,
                    "utilization_percent": round(occupied * 100 / STORAGE_CAPACITY, 1),
                    "total_units": sum(p.quantity for p in in_stock),
                    "distinct_products": len(products),
                    "generated_at": now,
                },
                "history": daily_history(7),
                "history_definition": (
                    "Each past day shows storage occupancy at the end of that day "
                    f"(23:59:59, {timezone.get_current_timezone_name()}), reconstructed from pallet load/unload "
                    "timestamps. Today's bar is the live current value. Capacity is 24 storage locations "
                    "(A1 is the transfer point and never counted)."
                ),
                # Rows 1-5; row 1 has 4 storage slots because A1 is the transfer point.
                "by_row": [
                    {"row": r, "occupied": row_counts.get(r, 0), "capacity": 4 if r == 1 else 5} for r in range(1, 6)
                ],
                "by_column": [
                    {"column": c, "occupied": col_counts.get(c, 0), "capacity": 4 if c == "A" else 5} for c in "ABCDE"
                ],
                "top_products": [{"product_name": n, "quantity": q} for n, q in products.most_common(5)],
                "oldest_pallets": [
                    {**PalletSerializer(p).data, "days_in_storage": (now - p.loaded_at).days} for p in oldest
                ],
                "recent_movements": MovementSerializer(
                    Movement.objects.select_related("pallet", "performed_by")[:10], many=True
                ).data,
            }
        )
