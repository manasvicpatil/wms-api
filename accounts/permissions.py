from rest_framework.permissions import BasePermission

from .models import Role


class HasRole(BasePermission):
    """Base class: subclasses list the roles allowed."""

    allowed_roles: tuple[str, ...] = ()
    message = "Your role does not allow this action."

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.role in self.allowed_roles)


class IsAdmin(HasRole):
    allowed_roles = (Role.ADMIN,)
    message = "Only admins can manage users."


class CanOperateStock(HasRole):
    allowed_roles = (Role.ADMIN, Role.TECHNICIAN)
    message = "Only technicians and admins can load or unload pallets."


class CanViewDashboard(HasRole):
    allowed_roles = (Role.ADMIN, Role.AUDITOR)
    message = "Only auditors and admins can view the dashboard."
