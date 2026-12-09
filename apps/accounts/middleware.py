from datetime import timedelta

from django.utils import timezone

from .models import User


class UserPresenceMiddleware:
    """Record recent authenticated activity without writing on every request."""

    update_interval = timedelta(minutes=1)

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if user and user.is_authenticated:
            now = timezone.now()
            if not user.last_seen_at or now - user.last_seen_at >= self.update_interval:
                User.objects.filter(pk=user.pk).update(last_seen_at=now)
                user.last_seen_at = now
        return self.get_response(request)
