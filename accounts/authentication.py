from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework import authentication, exceptions

from .models import AuthToken


class ExpiringTokenAuthentication(authentication.BaseAuthentication):
    """`Authorization: Bearer <key>` (or `Token <key>`) with idle expiry.

    A token expires after TOKEN_TTL_HOURS without use. Deactivated users are
    rejected even if they still hold a token.
    """

    keywords = ("bearer", "token")

    def authenticate(self, request):
        header = authentication.get_authorization_header(request).split()
        if not header or header[0].decode().lower() not in self.keywords:
            return None
        if len(header) != 2:
            raise exceptions.AuthenticationFailed("Invalid authorization header.")
        key = header[1].decode()

        try:
            token = AuthToken.objects.select_related("user").get(key=key)
        except AuthToken.DoesNotExist:
            raise exceptions.AuthenticationFailed("Invalid or expired session. Please sign in again.")

        now = timezone.now()
        if token.last_used < now - timedelta(hours=settings.TOKEN_TTL_HOURS):
            token.delete()
            raise exceptions.AuthenticationFailed("Session expired. Please sign in again.")
        if not token.user.is_active:
            token.delete()
            raise exceptions.AuthenticationFailed("This account has been deactivated.")

        # Avoid a write on every poll: refresh at most once a minute.
        if token.last_used < now - timedelta(minutes=1):
            AuthToken.objects.filter(pk=token.pk).update(last_used=now)
        return token.user, token

    def authenticate_header(self, request):
        return "Bearer"
