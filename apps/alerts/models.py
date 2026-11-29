import hashlib
import json
import math
import uuid

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from apps.core.constants import (ALERT_ICONS, ALERT_TYPES, SEVERITIES, SEVERITY_COLOR,
                                 SEVERITY_RANK)


def haversine_km(lat1, lng1, lat2, lng2):
    if None in (lat1, lng1, lat2, lng2):
        return None
    lat1, lng1, lat2, lng2 = map(lambda v: math.radians(float(v)), (lat1, lng1, lat2, lng2))
    d = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(d))


class Authority(models.Model):
    """Who can be alerted outside the business: police, fire, ambulance,
    private guard companies. Global (organization empty) or private to a client."""

    KINDS = [
        ("police", "Police"),
        ("fire", "Fire & Rescue"),
        ("ambulance", "Ambulance / EMS"),
        ("medical", "Hospital / clinic"),
        ("private_security", "Private security / guard force"),
        ("military", "Military / gendarmerie"),
        ("other", "Other"),
    ]
    ICONS = {"police": "bi-shield-shaded", "fire": "bi-fire", "ambulance": "bi-truck-front",
             "medical": "bi-hospital", "private_security": "bi-person-badge", "military": "bi-flag",
             "other": "bi-telephone"}

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey("orgs.Organization", null=True, blank=True, on_delete=models.CASCADE,
                                     related_name="authorities", help_text="Empty = available to every client")
    name = models.CharField(max_length=160)
    kind = models.CharField(max_length=20, choices=KINDS)
    phone = models.CharField(max_length=40, blank=True, help_text="Voice line (short codes like 117 allowed)")
    sms_number = models.CharField(max_length=40, blank=True)
    whatsapp = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    region = models.CharField(max_length=4, blank=True)
    address = models.CharField(max_length=255, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    is_national_line = models.BooleanField(default=False, help_text="National short code (e.g. 117) – dial only")
    available_24_7 = models.BooleanField(default=True)
    notes = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["kind", "name"]
        verbose_name_plural = "authorities"

    def __str__(self):
        return self.name

    @property
    def icon(self):
        return self.ICONS.get(self.kind, "bi-telephone")

    def available_channels(self):
        """Channels this authority can actually be reached on."""
        ch = []
        if self.phone:
            ch.append("voice")
        if self.sms_number:
            ch.append("sms")
        if self.whatsapp:
            ch.append("whatsapp")
        if self.email:
            ch.append("email")
        return ch

    def distance_to(self, lat, lng):
        return haversine_km(self.latitude, self.longitude, lat, lng)


class EscalationPolicy(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey("orgs.Organization", null=True, blank=True, on_delete=models.CASCADE,
                                     related_name="policies", help_text="Empty = platform template")
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    require_two_person_cancel = models.BooleanField(
        default=False, help_text="A second person must confirm before an alarm is closed as false")
    require_resolution_note = models.BooleanField(default=True)
    alert_types = models.JSONField(default=list, blank=True,
                                   help_text="Used automatically for these alert types when a rule has no policy")
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "escalation policies"

    def __str__(self):
        scope = self.organization.name if self.organization_id else "Platform"
        return f"{self.name} ({scope})"


class EscalationStep(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    policy = models.ForeignKey(EscalationPolicy, on_delete=models.CASCADE, related_name="steps")
    order = models.PositiveSmallIntegerField(default=1)
    name = models.CharField(max_length=120, blank=True)
    delay_seconds = models.PositiveIntegerField(default=0, help_text="Seconds after the incident opens")
    only_if_unacknowledged = models.BooleanField(default=True,
                                                 help_text="Skip this step when someone has acknowledged")
    target_roles = models.JSONField(default=list, blank=True)
    channels = models.JSONField(default=list, blank=True)
    authorities = models.ManyToManyField(Authority, blank=True, related_name="steps")
    authority_channels = models.JSONField(default=list, blank=True,
                                          help_text="How to reach the authorities (sms, voice, email, whatsapp)")
    sound_siren = models.BooleanField(default=False)

    class Meta:
        ordering = ["policy", "order", "delay_seconds"]

    def __str__(self):
        return f"{self.policy.name} · step {self.order} (+{self.delay_seconds}s)"


class Incident(models.Model):
    OPEN = "open"
    ACKED = "acknowledged"
    RESPONDING = "responding"
    RESOLVED = "resolved"
    FALSE = "false_alarm"
    STATUSES = [
        (OPEN, "Open"),
        (ACKED, "Acknowledged"),
        (RESPONDING, "Responding / dispatched"),
        (RESOLVED, "Resolved"),
        (FALSE, "False alarm"),
    ]
    ACTIVE_STATUSES = (OPEN, ACKED, RESPONDING)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ref = models.CharField(max_length=32, unique=True, editable=False)
    organization = models.ForeignKey("orgs.Organization", on_delete=models.CASCADE, related_name="incidents")
    branch = models.ForeignKey("orgs.Branch", on_delete=models.CASCADE, related_name="incidents")
    device = models.ForeignKey("devices.Device", null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="incidents")
    rule = models.ForeignKey("devices.TriggerRule", null=True, blank=True, on_delete=models.SET_NULL)
    policy = models.ForeignKey(EscalationPolicy, null=True, blank=True, on_delete=models.SET_NULL)
    alert_type = models.CharField(max_length=20, choices=ALERT_TYPES)
    severity = models.CharField(max_length=10, choices=SEVERITIES)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=14, choices=STATUSES, default=OPEN, db_index=True)
    is_drill = models.BooleanField(default=False)
    is_silent = models.BooleanField(default=False)
    trigger_count = models.PositiveIntegerField(default=1)
    trigger_payload = models.JSONField(default=dict, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    steps_done = models.JSONField(default=list, blank=True)
    opened_at = models.DateTimeField(default=timezone.now, db_index=True)
    opened_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="+")
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    acknowledged_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                        on_delete=models.SET_NULL, related_name="+")
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="+")
    cancel_requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                            on_delete=models.SET_NULL, related_name="+")
    cancel_requested_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True)
    last_activity_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-opened_at"]

    def __str__(self):
        return f"{self.ref} {self.title}"

    def save(self, *args, **kwargs):
        if not self.ref:
            today = timezone.localdate().strftime("%y%m%d")
            with transaction.atomic():
                count = Incident.objects.filter(ref__startswith=f"EG-{today}-").count() + 1
                ref = f"EG-{today}-{count:04d}"
                while Incident.objects.filter(ref=ref).exists():
                    count += 1
                    ref = f"EG-{today}-{count:04d}"
                self.ref = ref
        super().save(*args, **kwargs)

    # ---- presentation helpers
    @property
    def is_active(self):
        return self.status in self.ACTIVE_STATUSES

    @property
    def severity_color(self):
        return SEVERITY_COLOR.get(self.severity, "secondary")

    @property
    def severity_rank(self):
        return SEVERITY_RANK.get(self.severity, 0)

    @property
    def icon(self):
        return ALERT_ICONS.get(self.alert_type, "bi-bell")

    @property
    def lat(self):
        return self.latitude if self.latitude is not None else self.branch.latitude

    @property
    def lng(self):
        return self.longitude if self.longitude is not None else self.branch.longitude

    def maps_url(self):
        if self.lat is None:
            return ""
        return f"https://www.google.com/maps?q={self.lat},{self.lng}"

    def response_seconds(self):
        if not self.acknowledged_at:
            return None
        return int((self.acknowledged_at - self.opened_at).total_seconds())

    def age_seconds(self):
        end = self.closed_at or timezone.now()
        return int((end - self.opened_at).total_seconds())

    def next_step(self):
        if not self.policy_id or not self.is_active:
            return None
        for step in self.policy.steps.all().order_by("delay_seconds", "order"):
            if str(step.id) in (self.steps_done or []):
                continue
            if step.only_if_unacknowledged and self.status != self.OPEN:
                continue
            return step
        return None

    def to_payload(self):
        return {
            "id": str(self.id),
            "ref": self.ref,
            "title": self.title,
            "alert_type": self.alert_type,
            "alert_type_label": self.get_alert_type_display(),
            "severity": self.severity,
            "severity_color": self.severity_color,
            "status": self.status,
            "status_label": self.get_status_display(),
            "icon": self.icon,
            "is_drill": self.is_drill,
            "is_silent": self.is_silent,
            "organization": self.organization.name,
            "organization_id": str(self.organization_id),
            "branch": self.branch.name,
            "branch_id": str(self.branch_id),
            "device": self.device.name if self.device_id else "",
            "zone": self.device.zone if self.device_id else "",
            "lat": float(self.lat) if self.lat is not None else None,
            "lng": float(self.lng) if self.lng is not None else None,
            "opened_at": self.opened_at.isoformat(),
            "trigger_count": self.trigger_count,
            "url": f"/alerts/incidents/{self.id}/",
        }


class IncidentEvent(models.Model):
    """Timeline entry. Entries are hash-chained per incident, so any edit
    or deletion in the database is detectable (tamper-evident audit)."""

    KINDS = [
        ("opened", "Opened"),
        ("retrigger", "Re-triggered"),
        ("notified", "Notified"),
        ("escalated", "Escalated"),
        ("acknowledged", "Acknowledged"),
        ("note", "Note"),
        ("dispatch", "Authority alerted"),
        ("call", "Call placed"),
        ("siren", "Siren"),
        ("status", "Status change"),
        ("cancel_request", "Cancel requested"),
        ("resolved", "Resolved"),
        ("false_alarm", "False alarm"),
        ("reopened", "Reopened"),
        ("device", "Device update"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    incident = models.ForeignKey(Incident, on_delete=models.CASCADE, related_name="events")
    seq = models.PositiveIntegerField(default=0)
    kind = models.CharField(max_length=16, choices=KINDS)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    actor_label = models.CharField(max_length=150, blank=True)
    message = models.TextField()
    data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    prev_hash = models.CharField(max_length=64, blank=True)
    hash = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ["incident", "seq"]

    def compute_hash(self):
        body = json.dumps(
            {
                "incident": str(self.incident_id), "seq": self.seq, "kind": self.kind,
                "actor": self.actor_label, "message": self.message, "data": self.data,
                "created": self.created_at.isoformat(), "prev": self.prev_hash,
            },
            sort_keys=True, default=str,
        )
        return hashlib.sha256(body.encode()).hexdigest()

    def save(self, *args, **kwargs):
        if not self.hash:
            with transaction.atomic():
                last = (IncidentEvent.objects.select_for_update().filter(incident_id=self.incident_id)
                        .order_by("-seq").first())
                self.seq = (last.seq + 1) if last else 1
                self.prev_hash = last.hash if last else "0" * 64
                if self.actor_id and not self.actor_label:
                    self.actor_label = self.actor.get_full_name() or self.actor.get_username()
                self.hash = self.compute_hash()
                super().save(*args, **kwargs)
            return
        super().save(*args, **kwargs)

    @staticmethod
    def verify_chain(incident):
        prev = "0" * 64
        for ev in incident.events.order_by("seq"):
            if ev.prev_hash != prev or ev.compute_hash() != ev.hash:
                return False, ev.seq
            prev = ev.hash
        return True, None


class AuthorityDispatch(models.Model):
    STATUSES = [
        ("sent", "Sent"),
        ("failed", "Failed"),
        ("manual", "Logged (manual call)"),
        ("confirmed", "Confirmed by authority"),
        ("on_scene", "On scene"),
        ("stood_down", "Stood down"),
    ]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    incident = models.ForeignKey(Incident, on_delete=models.CASCADE, related_name="dispatches")
    authority = models.ForeignKey(Authority, on_delete=models.CASCADE, related_name="dispatches")
    channel = models.CharField(max_length=10)
    status = models.CharField(max_length=12, choices=STATUSES, default="sent")
    automatic = models.BooleanField(default=False)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    detail = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]


class Notification(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="eg_notifications")
    incident = models.ForeignKey(Incident, null=True, blank=True, on_delete=models.CASCADE,
                                 related_name="notifications")
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    severity = models.CharField(max_length=10, choices=SEVERITIES, default="info")
    url = models.CharField(max_length=300, blank=True)
    channels = models.JSONField(default=list, blank=True)
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def to_payload(self):
        return {
            "id": str(self.id), "title": self.title, "body": self.body, "severity": self.severity,
            "url": self.url, "created_at": self.created_at.isoformat(),
            "incident": self.incident.to_payload() if self.incident_id else None,
        }
