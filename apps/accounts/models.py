import uuid

from django.conf import settings
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver


class Profile(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    phone = models.CharField(max_length=40, blank=True, help_text="E.164 format, e.g. +2207001234")
    whatsapp = models.CharField(max_length=40, blank=True)
    job_title = models.CharField(max_length=120, blank=True)
    is_platform_staff = models.BooleanField(
        default=False, help_text="Platform operators: can configure devices, rules and policies for all clients."
    )
    notify_email = models.BooleanField(default=True)
    notify_sms = models.BooleanField(default=True)
    notify_whatsapp = models.BooleanField(default=False)
    notify_voice = models.BooleanField(default=True)
    avatar = models.ImageField(upload_to="avatars/", blank=True, null=True)
    play_siren = models.BooleanField(default=True, help_text="Play a siren in the browser on new critical alerts")
    totp_secret = models.CharField(max_length=64, blank=True)
    totp_enabled = models.BooleanField(default=False)
    last_seen_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"Profile<{self.user}>"


class SecurityEvent(models.Model):
    """Audit trail for authentication and sensitive actions."""

    KINDS = [
        ("login", "Login"),
        ("login_failed", "Login failed"),
        ("lockout", "Account locked"),
        ("logout", "Logout"),
        ("2fa_enabled", "2FA enabled"),
        ("2fa_disabled", "2FA disabled"),
        ("2fa_failed", "2FA failed"),
        ("device_command", "Device command"),
        ("config_change", "Configuration change"),
        ("access_change", "Access change"),
    ]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    username = models.CharField(max_length=150, blank=True)
    kind = models.CharField(max_length=20, choices=KINDS)
    detail = models.CharField(max_length=500, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.kind} {self.username} {self.created_at:%Y-%m-%d %H:%M}"


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def ensure_profile(sender, instance, created, **kwargs):
    if created:
        Profile.objects.get_or_create(user=instance)


def log_security(request, kind, detail="", user=None, username=""):
    ip = None
    ua = ""
    if request is not None:
        fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
        ip = (fwd.split(",")[0].strip() if fwd else request.META.get("REMOTE_ADDR")) or None
        ua = request.META.get("HTTP_USER_AGENT", "")[:300]
        if user is None and getattr(request, "user", None) is not None and request.user.is_authenticated:
            user = request.user
    SecurityEvent.objects.create(
        user=user, username=username or (user.get_username() if user else ""), kind=kind,
        detail=detail[:500], ip_address=ip, user_agent=ua,
    )
