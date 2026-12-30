import base64
import io
import time

import pyotp
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View

from .models import Profile, log_security

PENDING_KEY = "eg_2fa_pending"


def _client_ip(request):
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return fwd.split(",")[0].strip() if fwd else request.META.get("REMOTE_ADDR", "")


def _lock_key(username, request):
    return f"login-fail:{username.lower()}:{_client_ip(request)}"


def _safe_next(request, fallback="core:dashboard"):
    nxt = request.POST.get("next") or request.GET.get("next")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()},
                                               require_https=request.is_secure()):
        return nxt
    return fallback


class LoginView(View):
    template_name = "accounts/login.html"

    def get(self, request):
        if request.user.is_authenticated:
            return redirect("core:dashboard")
        return render(request, self.template_name, {"next": request.GET.get("next", "")})

    def post(self, request):
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        key = _lock_key(username, request)
        fails = cache.get(key, 0)
        if fails >= settings.LOGIN_MAX_ATTEMPTS:
            log_security(request, "lockout", "Locked out", username=username)
            messages.error(request, "Too many failed attempts. Try again in a few minutes.")
            return render(request, self.template_name, {"username": username}, status=429)

        user = authenticate(request, username=username, password=password)
        if user is None:
            cache.set(key, fails + 1, settings.LOGIN_LOCKOUT_SECONDS)
            log_security(request, "login_failed", f"attempt {fails + 1}", username=username)
            messages.error(request, "Invalid username or password.")
            return render(request, self.template_name, {"username": username}, status=401)

        cache.delete(key)
        profile, _ = Profile.objects.get_or_create(user=user)
        if profile.totp_enabled:
            request.session[PENDING_KEY] = {"uid": user.pk, "ts": int(time.time()),
                                            "next": _safe_next(request, "")}
            return redirect("accounts:2fa_verify")
        return self._finish(request, user)

    @staticmethod
    def _finish(request, user, nxt=None):
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        Profile.objects.filter(user=user).update(last_seen_at=timezone.now())
        log_security(request, "login", "", user=user)
        return redirect(nxt or _safe_next(request))


class TwoFactorVerifyView(View):
    template_name = "accounts/two_factor.html"

    def _pending_user(self, request):
        data = request.session.get(PENDING_KEY)
        if not data or time.time() - data.get("ts", 0) > 300:
            return None, None
        User = get_user_model()
        return User.objects.filter(pk=data["uid"], is_active=True).first(), data

    def get(self, request):
        user, _ = self._pending_user(request)
        if not user:
            return redirect("accounts:login")
        return render(request, self.template_name)

    def post(self, request):
        user, data = self._pending_user(request)
        if not user:
            messages.error(request, "Your sign-in expired. Please start again.")
            return redirect("accounts:login")
        code = request.POST.get("code", "").replace(" ", "")
        key = f"2fa-fail:{user.pk}"
        fails = cache.get(key, 0)
        if fails >= settings.LOGIN_MAX_ATTEMPTS:
            request.session.pop(PENDING_KEY, None)
            log_security(request, "lockout", "2FA lockout", user=user)
            messages.error(request, "Too many wrong codes. Sign in again later.")
            return redirect("accounts:login")
        if pyotp.TOTP(user.profile.totp_secret).verify(code, valid_window=1):
            cache.delete(key)
            request.session.pop(PENDING_KEY, None)
            return LoginView._finish(request, user, data.get("next") or None)
        cache.set(key, fails + 1, settings.LOGIN_LOCKOUT_SECONDS)
        log_security(request, "2fa_failed", "", user=user)
        messages.error(request, "That code is not valid.")
        return render(request, self.template_name, status=401)


class LogoutView(View):
    def post(self, request):
        if request.user.is_authenticated:
            log_security(request, "logout")
        logout(request)
        return redirect("accounts:login")

    get = post


class TwoFactorSetupView(LoginRequiredMixin, View):
    template_name = "accounts/two_factor_setup.html"

    def get(self, request):
        profile = request.user.profile
        if profile.totp_enabled:
            return render(request, self.template_name, {"enabled": True})
        secret = request.session.get("eg_2fa_secret") or pyotp.random_base32()
        request.session["eg_2fa_secret"] = secret
        uri = pyotp.TOTP(secret).provisioning_uri(name=request.user.get_username(), issuer_name=settings.SITE_NAME)
        qr_b64 = ""
        try:
            import qrcode

            img = qrcode.make(uri)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            qr_b64 = base64.b64encode(buf.getvalue()).decode()
        except Exception:  # noqa: BLE001
            pass
        return render(request, self.template_name, {"secret": secret, "uri": uri, "qr_b64": qr_b64})

    def post(self, request):
        profile = request.user.profile
        action = request.POST.get("action", "enable")
        if action == "disable":
            if not request.user.check_password(request.POST.get("password", "")):
                messages.error(request, "Password incorrect – 2FA left on.")
                return redirect("accounts:2fa_setup")
            profile.totp_enabled = False
            profile.totp_secret = ""
            profile.save(update_fields=["totp_enabled", "totp_secret"])
            log_security(request, "2fa_disabled")
            messages.warning(request, "Two-factor authentication disabled.")
            return redirect("accounts:profile")
        secret = request.session.get("eg_2fa_secret")
        code = request.POST.get("code", "").replace(" ", "")
        if secret and pyotp.TOTP(secret).verify(code, valid_window=1):
            profile.totp_secret = secret
            profile.totp_enabled = True
            profile.save(update_fields=["totp_secret", "totp_enabled"])
            request.session.pop("eg_2fa_secret", None)
            log_security(request, "2fa_enabled")
            messages.success(request, "Two-factor authentication is now on.")
            return redirect("accounts:profile")
        messages.error(request, "Code did not match. Check your phone's clock and try again.")
        return redirect("accounts:2fa_setup")


class ProfileView(LoginRequiredMixin, View):
    template_name = "accounts/profile.html"

    def get(self, request):
        from apps.core.permissions import memberships

        from .models import SecurityEvent

        return render(request, self.template_name, {
            "profile": request.user.profile,
            "memberships": memberships(request.user),
            "security_events": SecurityEvent.objects.filter(user=request.user)[:15],
        })

    def post(self, request):
        user = request.user
        p = user.profile
        action = request.POST.get("action", "profile")
        if action == "password":
            from django.contrib.auth import update_session_auth_hash
            from django.contrib.auth.password_validation import ValidationError, validate_password

            if not user.check_password(request.POST.get("current", "")):
                messages.error(request, "Current password is incorrect.")
                return redirect("accounts:profile")
            new = request.POST.get("new", "")
            if new != request.POST.get("confirm", ""):
                messages.error(request, "New passwords do not match.")
                return redirect("accounts:profile")
            try:
                validate_password(new, user)
            except ValidationError as exc:
                messages.error(request, " ".join(exc.messages))
                return redirect("accounts:profile")
            user.set_password(new)
            user.save()
            update_session_auth_hash(request, user)
            log_security(request, "config_change", "password changed")
            messages.success(request, "Password changed.")
            return redirect("accounts:profile")

        user.first_name = request.POST.get("first_name", "").strip()[:150]
        user.last_name = request.POST.get("last_name", "").strip()[:150]
        user.email = request.POST.get("email", "").strip()[:254]
        user.save(update_fields=["first_name", "last_name", "email"])
        if request.FILES.get("avatar"):
            p.avatar = request.FILES["avatar"]
        p.phone = request.POST.get("phone", "").strip()[:40]
        p.whatsapp = request.POST.get("whatsapp", "").strip()[:40]
        p.job_title = request.POST.get("job_title", "").strip()[:120]
        for f in ("notify_email", "notify_sms", "notify_whatsapp", "notify_voice", "play_siren"):
            setattr(p, f, request.POST.get(f) == "on")
        p.save()
        messages.success(request, "Profile updated.")
        return redirect("accounts:profile")
