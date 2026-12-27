"""Configure > Tuya connection.

Every platform operator can see the state and run a check. Entering, switching,
pausing and removing accounts is for platform administrators (superusers) and
asks for their own password again."""
from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View

from apps.accounts.models import log_security
from apps.core.permissions import StaffRequiredMixin
from apps.core.utils import p_bool, p_int, p_str, p_uuid

from .models import Device, TuyaAccount
from .tuya_config import (CUSTOM, DATA_CENTRES, TRIAL_CALLS, SecretUnreadable, centre_of, connection_state,
                          env_config, find_centre, get_config, monthly_calls, poll_now, run_checks)


class PlatformAdminMixin(StaffRequiredMixin):
    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not request.user.is_superuser:
            raise PermissionDenied("Platform administrators only")
        return super().dispatch(request, *args, **kwargs)


def _real_devices():
    return Device.objects.filter(is_active=True, is_simulated=False).exclude(tuya_device_id="").count()


def _max_poll():
    """A device counts as offline after DEVICE_OFFLINE_AFTER_SECONDS without news, so ask at least twice in that time."""
    return max(settings.DEVICE_OFFLINE_AFTER_SECONDS // 2, 15)


def _password_ok(request):
    """The administrator's own password, with the same lockout as the login page."""
    key = f"tuya-confirm-fail:{request.user.pk}"
    fails = cache.get(key, 0)
    if fails >= settings.LOGIN_MAX_ATTEMPTS:
        return "Too many wrong passwords. Try again in a few minutes."
    if request.user.check_password(request.POST.get("confirm_password", "")):
        cache.delete(key)
        return ""
    cache.set(key, fails + 1, settings.LOGIN_LOCKOUT_SECONDS)
    log_security(request, "login_failed", "wrong password when changing the Tuya connection")
    return "That is not your EasyGuard password. Nothing was changed."


def _activate(account):
    """Make this the account in use. The caller saves the other fields first."""
    with transaction.atomic():
        TuyaAccount.objects.filter(is_active=True).exclude(pk=account.pk).update(is_active=False)
        account.is_active, account.is_paused, account.active_since = True, False, timezone.now()
        account.save()
    poll_now()


def _store_check(account, result):
    account.last_check, account.last_checked_at = result, timezone.now()


class TuyaSettingsView(StaffRequiredMixin, View):
    def get(self, request):
        cfg, env, n = get_config(), env_config(), _real_devices()
        active = TuyaAccount.objects.filter(is_active=True).first()
        calls, plan = monthly_calls(n, cfg.poll_seconds), active.plan_calls if active else TRIAL_CALLS
        centre = DATA_CENTRES.get(centre_of(cfg.endpoint))
        return render(request, "devices/tuya_settings.html", {
            "cfg": cfg, "state": connection_state(cfg), "active": active, "devices": n,
            "centre": f"{centre['name']}" if centre else "Custom address",
            "accounts": TuyaAccount.objects.select_related("updated_by"),
            "env_ready": env.has_credentials, "calls": calls, "plan": plan,
            "calls_pct": min(100, round(calls * 100 / plan)) if plan else 100, "over": calls > plan,
            "can_edit": request.user.is_superuser,
        })


class TuyaStatusView(StaffRequiredMixin, View):
    def get(self, request):
        return JsonResponse(connection_state())


class TuyaCheckView(StaffRequiredMixin, View):
    """Check the account in use, now."""

    def post(self, request):
        cfg = get_config()
        if cfg.problem or not cfg.has_credentials:
            return JsonResponse({"ok": False, "steps": [
                {"state": "fail", "title": cfg.problem or "No Tuya account is connected", "detail": "", "fix": ""}]})
        result = run_checks(cfg.access_id, cfg.access_secret, cfg.endpoint)
        if cfg.account_id:
            TuyaAccount.objects.filter(pk=cfg.account_id).update(last_check=result, last_checked_at=timezone.now())
        return JsonResponse(result)


class TuyaAccountFormView(PlatformAdminMixin, View):
    def _ctx(self, request, a, **extra):
        return {"a": a, "centres": DATA_CENTRES, "custom": CUSTOM, "devices": _real_devices(),
                "max_poll": _max_poll(), "trial": TRIAL_CALLS, "insecure": not request.is_secure(), **extra}

    def get(self, request, pk=None):
        a = get_object_or_404(TuyaAccount, pk=pk) if pk else TuyaAccount(poll_seconds=min(120, _max_poll()))
        return render(request, "devices/tuya_account_form.html", self._ctx(request, a))

    @staticmethod
    def read(request, a):
        """Form -> account (not saved). Returns (secret, error)."""
        old_id = a.access_id
        a.label = p_str(request.POST, "label", 80) or "Tuya account"
        a.access_id = p_str(request.POST, "access_id", 80)
        a.data_centre = request.POST.get("data_centre", "eu")
        if a.data_centre in DATA_CENTRES:
            dc = DATA_CENTRES[a.data_centre]
            a.endpoint, a.mq_endpoint = dc["endpoint"], dc["mq"]
        else:
            a.data_centre = CUSTOM
            a.endpoint = p_str(request.POST, "endpoint", 200).rstrip("/")
            a.mq_endpoint = p_str(request.POST, "mq_endpoint", 200)
        a.push_enabled = p_bool(request.POST, "push_enabled")
        a.mq_env = "event-test" if request.POST.get("mq_env") == "event-test" else "event"
        a.poll_seconds = p_int(request.POST, "poll_seconds", 120, 5, _max_poll())
        a.plan_calls = p_int(request.POST, "plan_calls", TRIAL_CALLS, 1, 2_000_000_000)
        secret = p_str(request.POST, "access_secret", 200)
        if not a.access_id:
            return "", "Enter the Access ID."
        if a.data_centre == CUSTOM and not a.endpoint.startswith("https://"):
            return "", "The API address must start with https://"
        if a.mq_endpoint and not a.mq_endpoint.startswith("wss://"):
            return "", "The push address must start with wss://"
        if not secret:
            if a._state.adding or a.access_id != old_id:
                return "", "Enter the Access Secret that belongs to this Access ID."
            try:
                secret = a.get_secret()
            except SecretUnreadable as exc:
                return "", str(exc)
        return secret, ""

    def post(self, request, pk=None):
        a = get_object_or_404(TuyaAccount, pk=pk) if pk else TuyaAccount()
        was_active, before = a.is_active, a.to_config().fingerprint if pk else ""
        secret, error = self.read(request, a)
        error = error or _password_ok(request)

        def again(**extra):
            return render(request, "devices/tuya_account_form.html", self._ctx(request, a, **extra))

        if error:
            messages.error(request, error)
            return again()
        go_live = was_active or request.POST.get("action") == "connect"
        result = run_checks(a.access_id, secret, a.endpoint)
        if go_live and not result["ok"] and not p_bool(request.POST, "force"):
            messages.error(request, "Tuya did not accept this account, so nothing was changed. "
                                    "The connection you had is still in use.")
            return again(result=result, offer_force=True)
        a.set_secret(secret)
        a.updated_by = request.user
        _store_check(a, result)
        if go_live and not (was_active and a.to_config().fingerprint == before):
            paused = a.is_paused
            _activate(a)
            if was_active and paused:  # editing a paused account does not start it
                a.is_paused = True
                a.save(update_fields=["is_paused"])
        else:
            a.save()
            poll_now()
        log_security(request, "config_change", f"Tuya account saved{' and connected' if go_live else ''}: "
                                               f"{a.label} ({a.masked_id}, {a.centre_name})")
        messages.success(request, f"{a.label} saved" + (" and in use. No restart is needed." if go_live else "."))
        return redirect("devices:tuya")


class TuyaTryView(PlatformAdminMixin, View):
    """Test the form, or look for its data centre, without saving anything."""

    def post(self, request):
        a = get_object_or_404(TuyaAccount, pk=p_uuid(request.POST, "account")) if request.POST.get("account") \
            else TuyaAccount()
        secret, error = TuyaAccountFormView.read(request, a)
        if error:
            return JsonResponse({"error": error})
        if request.POST.get("what") == "find":
            return JsonResponse({"centres": find_centre(a.access_id, secret)})
        return JsonResponse(run_checks(a.access_id, secret, a.endpoint))


class TuyaActionView(PlatformAdminMixin, View):
    def post(self, request):
        action = request.POST.get("action")
        error = _password_ok(request)
        if error:
            messages.error(request, error)
            return redirect("devices:tuya")
        if action == "import_env":
            done = self.import_env(request)
        elif action == "use_env":
            TuyaAccount.objects.filter(is_active=True).update(is_active=False)
            poll_now()
            done = "Tuya account from .env is in use" if env_config().has_credentials else "Tuya disconnected"
        else:
            a = get_object_or_404(TuyaAccount, pk=p_uuid(request.POST, "account"))
            done = getattr(self, f"do_{action}", self.unknown)(request, a)
        if done:
            log_security(request, "config_change", done)
            messages.success(request, f"{done}.")
        return redirect("devices:tuya")

    def unknown(self, request, a):
        messages.error(request, "Unknown action.")

    def import_env(self, request):
        env = env_config()
        if not env.has_credentials:
            messages.error(request, "There is no Tuya account in .env.")
            return None
        a = TuyaAccount(label="Main Tuya account", access_id=env.access_id, endpoint=env.endpoint,
                        mq_endpoint=env.mq_endpoint, mq_env=env.mq_env, data_centre=centre_of(env.endpoint),
                        poll_seconds=min(env.poll_seconds, _max_poll()), updated_by=request.user)
        a.set_secret(env.access_secret)
        _activate(a)
        return "Tuya account moved from .env into the app"

    def do_activate(self, request, a):
        try:
            result = run_checks(a.access_id, a.get_secret(), a.endpoint)
        except SecretUnreadable as exc:
            messages.error(request, str(exc))
            return None
        _store_check(a, result)
        if not result["ok"] and not p_bool(request.POST, "force"):
            a.save(update_fields=["last_check", "last_checked_at"])
            bad = result["steps"][-1]
            messages.error(request, f"Not switched: {bad['title']}. {bad['fix'] or bad['detail']}")
            return None
        _activate(a)
        for s in result["steps"]:
            if s["state"] == "warn":
                messages.warning(request, f"{s['title']}. {s['fix']}")
        return f"Tuya account switched to {a.label}"

    def do_pause(self, request, a):
        a.is_paused = True
        a.save(update_fields=["is_paused"])
        return f"Tuya connection paused ({a.label})"

    def do_resume(self, request, a):
        if not a.is_active:
            return self.unknown(request, a)
        _activate(a)
        return f"Tuya connection resumed ({a.label})"

    def do_delete(self, request, a):
        if a.is_active:
            messages.error(request, "This account is in use. Switch to another one or disconnect it first.")
            return None
        a.delete()
        return f"Tuya account removed: {a.label}"
