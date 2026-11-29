from django.contrib.auth import authenticate
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import AuthToken, Role, User
from .permissions import IsAdmin
from .serializers import (
    ChangePasswordSerializer,
    LoginSerializer,
    ProfileUpdateSerializer,
    SetPasswordSerializer,
    UserCreateSerializer,
    UserSerializer,
    UserUpdateSerializer,
)


class LoginView(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_scope = "login"

    def get_throttles(self):
        from rest_framework.throttling import ScopedRateThrottle

        return [ScopedRateThrottle()]

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = authenticate(
            request,
            username=serializer.validated_data["username"],
            password=serializer.validated_data["password"],
        )
        # Same message for unknown user, wrong password and inactive user.
        if user is None or not user.is_active:
            return Response(
                {"detail": "Invalid username or password.", "code": "invalid_credentials"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        token = AuthToken.objects.create(user=user)
        User.objects.filter(pk=user.pk).update(last_login=timezone.now())
        return Response({"token": token.key, "user": UserSerializer(user).data})


class LogoutView(APIView):
    def post(self, request):
        if isinstance(request.auth, AuthToken):
            request.auth.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class LogoutAllView(APIView):
    """Sign out every session of the current user, including this one."""

    def post(self, request):
        request.user.auth_tokens.all().delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    """GET own profile; PATCH name, email or profile picture."""

    def get(self, request):
        return Response(UserSerializer(request.user).data)

    def patch(self, request):
        serializer = ProfileUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        user = request.user
        for field, value in serializer.validated_data.items():
            setattr(user, field, value)
        user.save(update_fields=[*serializer.validated_data.keys(), "is_staff"])
        return Response(UserSerializer(user).data)


class ChangePasswordView(APIView):
    """Change own password. Other sessions are signed out; this one stays."""

    def post(self, request):
        serializer = ChangePasswordSerializer(data=request.data, context={"user": request.user})
        serializer.is_valid(raise_exception=True)
        user = request.user
        with transaction.atomic():
            user.set_password(serializer.validated_data["new_password"])
            user.save()
            user.auth_tokens.exclude(pk=getattr(request.auth, "pk", None)).delete()
        return Response({"detail": "Password changed. Your other sessions were signed out."})


def get_manageable_user(request, pk: int) -> User:
    try:
        target = User.objects.get(pk=pk)
    except User.DoesNotExist:
        raise NotFound("User not found.")
    if target.pk == request.user.pk:
        raise PermissionDenied("You cannot change your own account here.")
    if target.role == Role.ADMIN:
        raise PermissionDenied("Admin accounts cannot be changed through user administration.")
    return target


class UserListCreateView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        users = User.objects.order_by("role", "username")
        return Response(UserSerializer(users, many=True).data)

    def post(self, request):
        serializer = UserCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(UserSerializer(user).data, status=status.HTTP_201_CREATED)


class UserDetailView(APIView):
    permission_classes = [IsAdmin]

    def patch(self, request, pk: int):
        target = get_manageable_user(request, pk)
        serializer = UserUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with transaction.atomic():
            if "role" in data:
                target.role = data["role"]
            if "is_active" in data:
                target.is_active = data["is_active"]
            target.save()
            if not target.is_active or "role" in data:
                # Role change or deactivation ends existing sessions.
                target.auth_tokens.all().delete()
        return Response(UserSerializer(target).data)

    def delete(self, request, pk: int):
        """Remove access: deactivate (history stays attributable) and revoke sessions."""
        target = get_manageable_user(request, pk)
        with transaction.atomic():
            target.is_active = False
            target.save()
            target.auth_tokens.all().delete()
        return Response(UserSerializer(target).data)


class UserSetPasswordView(APIView):
    permission_classes = [IsAdmin]

    def post(self, request, pk: int):
        target = get_manageable_user(request, pk)
        serializer = SetPasswordSerializer(data=request.data, context={"user": target})
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            target.set_password(serializer.validated_data["password"])
            target.save()
            target.auth_tokens.all().delete()
        return Response({"detail": "Password updated. Existing sessions were signed out."})
