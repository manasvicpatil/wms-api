import secrets

from django.contrib.auth.models import AbstractUser
from django.db import models


class Role(models.TextChoices):
    ADMIN = "admin", "Admin"
    AUDITOR = "auditor", "Auditor"
    TECHNICIAN = "technician", "Technician"


class User(AbstractUser):
    """Application user. Exactly one role per user."""

    role = models.CharField(max_length=16, choices=Role.choices, default=Role.AUDITOR)
    # Small profile picture stored in the database as a data URL (resized in
    # the browser to 128 px), so it survives hosts with ephemeral disks.
    avatar = models.TextField(blank=True, default="")

    @property
    def display_name(self) -> str:
        full = f"{self.first_name} {self.last_name}".strip()
        return full or self.username

    @property
    def is_admin_role(self) -> bool:
        return self.role == Role.ADMIN

    def save(self, *args, **kwargs):
        # Keep Django's staff flag aligned with the admin role so the
        # optional Django admin site follows the same rule.
        self.is_staff = self.role == Role.ADMIN or self.is_superuser
        super().save(*args, **kwargs)


def generate_key() -> str:
    return secrets.token_hex(32)


class AuthToken(models.Model):
    """Bearer token. A user may hold several (one per browser session)."""

    key = models.CharField(max_length=64, unique=True, default=generate_key)
    user = models.ForeignKey(User, related_name="auth_tokens", on_delete=models.CASCADE)
    created = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"Token for {self.user.username}"
