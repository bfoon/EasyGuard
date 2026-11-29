from django.conf import settings
from django.shortcuts import redirect

ALLOWED_PREFIXES = ("/accounts/", "/static/", "/media/", "/django-admin/logout")


class TwoFactorEnforcementMiddleware:
    """Optionally force platform staff to enrol in TOTP before continuing."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.REQUIRE_2FA_FOR_STAFF and request.user.is_authenticated \
                and not request.path.startswith(ALLOWED_PREFIXES):
            from apps.core.permissions import is_platform_staff

            profile = getattr(request.user, "profile", None)
            if is_platform_staff(request.user) and profile and not profile.totp_enabled:
                return redirect("accounts:2fa_setup")
        return self.get_response(request)
