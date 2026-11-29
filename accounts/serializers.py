import base64
import binascii
import re

from django.contrib.auth import password_validation
from rest_framework import serializers

from .models import Role, User

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,150}$")
MANAGEABLE_ROLES = (Role.AUDITOR, Role.TECHNICIAN)


AVATAR_RE = re.compile(r"^data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)$")
MAX_AVATAR_CHARS = 150_000  # ~110 KB image; the UI sends ~10 KB


class UserSerializer(serializers.ModelSerializer):
    display_name = serializers.CharField(read_only=True)

    class Meta:
        model = User
        fields = (
            "id",
            "username",
            "display_name",
            "first_name",
            "last_name",
            "email",
            "avatar",
            "role",
            "is_active",
            "date_joined",
            "last_login",
        )
        read_only_fields = fields


class ProfileUpdateSerializer(serializers.Serializer):
    """Fields a user may change about themselves. Role and username are not here."""

    first_name = serializers.CharField(max_length=60, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=60, required=False, allow_blank=True)
    email = serializers.EmailField(max_length=254, required=False, allow_blank=True)
    avatar = serializers.CharField(required=False, allow_blank=True, trim_whitespace=True)

    def validate_first_name(self, value):
        return " ".join(value.split())

    def validate_last_name(self, value):
        return " ".join(value.split())

    def validate_avatar(self, value):
        if value == "":
            return value
        if len(value) > MAX_AVATAR_CHARS:
            raise serializers.ValidationError("Profile picture is too large. Use an image under 100 KB.")
        match = AVATAR_RE.match(value)
        if not match:
            raise serializers.ValidationError("Profile picture must be a PNG, JPEG or WebP image.")
        try:
            base64.b64decode(match.group(2), validate=True)
        except (binascii.Error, ValueError):
            raise serializers.ValidationError("Profile picture data is corrupted.")
        return value


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(max_length=128, trim_whitespace=False)
    new_password = serializers.CharField(max_length=128, trim_whitespace=False)

    def validate_current_password(self, value):
        if not self.context["user"].check_password(value):
            raise serializers.ValidationError("Current password is incorrect.")
        return value

    def validate_new_password(self, value):
        try:
            return validate_new_password(value, self.context["user"])
        except serializers.ValidationError:
            raise
        except Exception as exc:
            raise serializers.ValidationError(list(getattr(exc, "messages", [str(exc)])))

    def validate(self, attrs):
        if attrs["current_password"] == attrs["new_password"]:
            raise serializers.ValidationError({"new_password": ["Choose a password different from the current one."]})
        return attrs


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150, trim_whitespace=True)
    password = serializers.CharField(max_length=128, trim_whitespace=False)


def validate_new_password(value: str, user: User | None = None) -> str:
    if any(ch.isspace() for ch in value):
        raise serializers.ValidationError("Password must not contain whitespace.")
    if len(value) > 128:
        raise serializers.ValidationError("Password must be at most 128 characters.")
    password_validation.validate_password(value, user=user)
    return value


class UserCreateSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(max_length=128, trim_whitespace=False, write_only=True)
    role = serializers.ChoiceField(choices=[(r.value, r.label) for r in MANAGEABLE_ROLES])

    def validate_username(self, value):
        value = value.strip()
        if not USERNAME_RE.match(value):
            raise serializers.ValidationError(
                "Username must be 3-150 characters: letters, digits, underscore, dot or hyphen."
            )
        if User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError("A user with this username already exists.")
        return value

    def validate(self, attrs):
        candidate = User(username=attrs["username"])
        try:
            validate_new_password(attrs["password"], candidate)
        except Exception as exc:  # Django ValidationError -> DRF field error
            messages = getattr(exc, "messages", None) or getattr(exc, "detail", [str(exc)])
            raise serializers.ValidationError({"password": list(messages)})
        return attrs

    def create(self, validated_data):
        user = User(username=validated_data["username"], role=validated_data["role"])
        user.set_password(validated_data["password"])
        user.save()
        return user


class UserUpdateSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=[(r.value, r.label) for r in MANAGEABLE_ROLES], required=False)
    is_active = serializers.BooleanField(required=False)


class SetPasswordSerializer(serializers.Serializer):
    password = serializers.CharField(max_length=128, trim_whitespace=False)

    def validate_password(self, value):
        try:
            return validate_new_password(value, self.context.get("user"))
        except serializers.ValidationError:
            raise
        except Exception as exc:
            raise serializers.ValidationError(list(getattr(exc, "messages", [str(exc)])))
