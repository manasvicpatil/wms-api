from django.contrib import admin
from django.http import JsonResponse
from django.urls import path

from accounts import api as accounts_api
from warehouse import api as warehouse_api


def root(request):
    return JsonResponse({"service": "warehouse-management-api", "health": "/health/", "api": "/api/"})


urlpatterns = [
    path("", root),
    path("health/", warehouse_api.health),
    path("django-admin/", admin.site.urls),
    # Auth
    path("api/auth/login/", accounts_api.LoginView.as_view()),
    path("api/auth/logout/", accounts_api.LogoutView.as_view()),
    path("api/auth/me/", accounts_api.MeView.as_view()),
    path("api/auth/change-password/", accounts_api.ChangePasswordView.as_view()),
    path("api/auth/logout-all/", accounts_api.LogoutAllView.as_view()),
    # User administration (admin only)
    path("api/users/", accounts_api.UserListCreateView.as_view()),
    path("api/users/<int:pk>/", accounts_api.UserDetailView.as_view()),
    path("api/users/<int:pk>/set-password/", accounts_api.UserSetPasswordView.as_view()),
    # Warehouse
    path("api/warehouse/", warehouse_api.WarehouseView.as_view()),
    path("api/pallets/", warehouse_api.PalletListView.as_view()),
    path("api/pallets/<int:pk>/", warehouse_api.PalletDetailView.as_view()),
    path("api/operations/load/", warehouse_api.LoadView.as_view()),
    path("api/operations/unload/", warehouse_api.UnloadView.as_view()),
    path("api/movements/", warehouse_api.MovementListView.as_view()),
    path("api/holds/", warehouse_api.HoldListView.as_view()),
    path("api/locations/<str:code>/hold/", warehouse_api.HoldView.as_view()),
    path("api/shuttle/", warehouse_api.ShuttleView.as_view()),
    path("api/dashboard/", warehouse_api.DashboardView.as_view()),
    path("api/occupancy-history/", warehouse_api.OccupancyHistoryView.as_view()),
]
