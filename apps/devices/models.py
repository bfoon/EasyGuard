import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.constants import ALERT_TYPES, SEVERITIES


class Device(models.Model):
    HUB = "alarm_hub"
    CATEGORIES = [
        (HUB, "Alarm hub / control panel"),
        ("door_contact", "Door / window contact"),
        ("motion_pir", "Motion (PIR) sensor"),
        ("smoke", "Smoke detector"),
        ("gas", "Gas detector"),
        ("water_leak", "Water leak sensor"),
        ("glass_break", "Glass-break sensor"),
        ("panic_button", "Panic / SOS button"),
        ("siren", "Siren / strobe"),
        ("camera", "Camera"),
        ("smart_lock", "Smart lock"),
        ("other", "Other"),
    ]
    ICONS = {
        HUB: "bi-shield-lock", "door_contact": "bi-door-open", "motion_pir": "bi-person-walking",
        "smoke": "bi-fire", "gas": "bi-cloud-haze2", "water_leak": "bi-droplet-half",
        "glass_break": "bi-window-x", "panic_button": "bi-exclamation-octagon", "siren": "bi-megaphone",
        "camera": "bi-camera-video", "smart_lock": "bi-lock", "other": "bi-cpu",
    }

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    branch = models.ForeignKey("orgs.Branch", on_delete=models.CASCADE, related_name="devices")
    name = models.CharField(max_length=160)
    category = models.CharField(max_length=20, choices=CATEGORIES, default="other")
    tuya_device_id = models.CharField(max_length=64, blank=True, db_index=True,
                                      help_text="Device ID from Smart Life / Tuya IoT platform")
    product_name = models.CharField(max_length=160, blank=True)
    model = models.CharField(max_length=120, blank=True)
    zone = models.CharField(max_length=120, blank=True, help_text="e.g. 'Cash office rear door'")
    floor = models.CharField(max_length=30, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)

    # live state
    online = models.BooleanField(default=False)
    battery = models.IntegerField(null=True, blank=True)
    signal = models.IntegerField(null=True, blank=True)
    last_seen = models.DateTimeField(null=True, blank=True)
    last_status = models.JSONField(default=dict, blank=True)
    capabilities = models.JSONField(default=list, blank=True, help_text="Data-point spec from Tuya")
    last_synced_at = models.DateTimeField(null=True, blank=True)

    # control mapping (configurable per product)
    arm_code = models.CharField(max_length=60, blank=True, default="master_mode")
    arm_values = models.JSONField(default=dict, blank=True,
                                  help_text='{"disarmed":"disarmed","armed_away":"arm","armed_home":"home"}')
    siren_code = models.CharField(max_length=60, blank=True, default="alarm_switch")

    monitor_offline = models.BooleanField(default=True, help_text="Raise an alert when the device stops reporting")
    is_simulated = models.BooleanField(default=False, help_text="Virtual device for drills and testing")
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)
    installed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")
    installed_at = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["branch__name", "name"]
        constraints = [
            models.UniqueConstraint(fields=["tuya_device_id"], condition=~models.Q(tuya_device_id=""),
                                    name="unique_tuya_device_id"),
        ]

    def __str__(self):
        return f"{self.name} ({self.branch.name})"

    @property
    def icon(self):
        return self.ICONS.get(self.category, "bi-cpu")

    @property
    def lat(self):
        return self.latitude if self.latitude is not None else self.branch.latitude

    @property
    def lng(self):
        return self.longitude if self.longitude is not None else self.branch.longitude

    @property
    def is_tuya(self):
        return bool(self.tuya_device_id) and not self.is_simulated

    def effective_arm_values(self):
        return self.arm_values or {"disarmed": "disarmed", "armed_away": "arm", "armed_home": "home"}

    def capability_codes(self):
        out = []
        for cap in self.capabilities or []:
            code = cap.get("code") if isinstance(cap, dict) else None
            if code:
                out.append(code)
        return out

    def health(self):
        if not self.is_active:
            return "inactive"
        if not self.online:
            return "offline"
        if self.battery is not None and self.battery <= 20:
            return "low_battery"
        return "ok"

    def seconds_since_seen(self):
        if not self.last_seen:
            return None
        return int((timezone.now() - self.last_seen).total_seconds())


class TriggerRule(models.Model):
    """When a device data-point matches, open an incident and run a policy."""

    OPERATORS = [
        ("eq", "equals"),
        ("neq", "not equal"),
        ("gt", "greater than"),
        ("lt", "less than"),
        ("gte", "≥"),
        ("lte", "≤"),
        ("in", "is one of (comma list)"),
        ("truthy", "is true / active"),
        ("changed", "changes"),
    ]
    SCHEDULES = [
        ("always", "Always"),
        ("armed", "Only when branch is armed"),
        ("closed", "Only outside opening hours"),
        ("armed_or_closed", "When armed OR outside opening hours"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name="rules")
    name = models.CharField(max_length=120)
    dp_code = models.CharField(max_length=80, help_text="Tuya data-point code, e.g. doorcontact_state")
    operator = models.CharField(max_length=10, choices=OPERATORS, default="eq")
    value = models.CharField(max_length=120, blank=True)
    alert_type = models.CharField(max_length=20, choices=ALERT_TYPES, default="intrusion")
    severity = models.CharField(max_length=10, choices=SEVERITIES, default="high")
    schedule = models.CharField(max_length=20, choices=SCHEDULES, default="always")
    policy = models.ForeignKey("alerts.EscalationPolicy", null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="rules")
    cooldown_seconds = models.PositiveIntegerField(default=120)
    sound_siren = models.BooleanField(default=False, help_text="Switch on branch sirens when triggered")
    is_silent = models.BooleanField(default=False, help_text="Silent alarm: never sound on-site sirens (duress)")
    is_active = models.BooleanField(default=True)
    last_fired_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["device__name", "name"]

    def __str__(self):
        return f"{self.name} [{self.dp_code} {self.operator} {self.value}]"

    # ---- evaluation
    @staticmethod
    def _norm(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        return str(v).strip().lower()

    @staticmethod
    def _num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def matches(self, value):
        if value is None:
            return False
        op, target = self.operator, self.value
        if op == "truthy":
            return self._norm(value) in ("true", "1", "alarm", "on", "open", "pir", "sos", "yes", "detected")
        if op == "eq":
            return self._norm(value) == self._norm(target)
        if op == "neq":
            return self._norm(value) != self._norm(target)
        if op == "in":
            return self._norm(value) in [self._norm(t) for t in target.split(",")]
        a, b = self._num(value), self._num(target)
        if a is None or b is None:
            return False
        return {"gt": a > b, "lt": a < b, "gte": a >= b, "lte": a <= b}.get(op, False)

    def schedule_allows(self, branch):
        if self.schedule == "always":
            return True
        armed = branch.is_armed
        open_now = branch.is_open_now()
        closed = open_now is False
        if self.schedule == "armed":
            return armed
        if self.schedule == "closed":
            return closed
        return armed or closed

    def in_cooldown(self):
        if not self.last_fired_at:
            return False
        return (timezone.now() - self.last_fired_at).total_seconds() < self.cooldown_seconds


class DeviceEvent(models.Model):
    """Raw telemetry received from Tuya (poll / push) or simulator."""

    SOURCES = [("poll", "Cloud poll"), ("mq", "Cloud push"), ("webhook", "Webhook"), ("sim", "Simulator"),
               ("command", "Command")]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name="events")
    source = models.CharField(max_length=10, choices=SOURCES)
    changes = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]


class DeviceCommand(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name="commands")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    code = models.CharField(max_length=80)
    value = models.JSONField(null=True)
    reason = models.CharField(max_length=200, blank=True)
    success = models.BooleanField(default=False)
    response = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class TuyaAccount(models.Model):
    """A Tuya cloud project entered in the app. One is active; the others are
    kept to switch back to. The secret is stored encrypted and never shown."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    label = models.CharField(max_length=80)
    access_id = models.CharField(max_length=80)
    secret_sealed = models.TextField(editable=False)
    data_centre = models.CharField(max_length=10, default="eu")
    endpoint = models.CharField(max_length=200)
    mq_endpoint = models.CharField(max_length=200, blank=True)
    mq_env = models.CharField(max_length=12, default="event",
                              choices=[("event", "Production"), ("event-test", "Test")])
    push_enabled = models.BooleanField(default=True)
    poll_seconds = models.PositiveIntegerField(default=120)
    plan_calls = models.PositiveIntegerField(default=26000, help_text="API calls per month in the Tuya plan")
    is_active = models.BooleanField(default=False)
    is_paused = models.BooleanField(default=False)
    active_since = models.DateTimeField(null=True, blank=True)
    last_check = models.JSONField(default=dict, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_active", "label"]
        constraints = [models.UniqueConstraint(fields=["is_active"], condition=models.Q(is_active=True),
                                               name="one_active_tuya_account")]

    def __str__(self):
        return self.label

    @property
    def masked_id(self):
        a = self.access_id
        return f"{a[:4]}••••{a[-3:]}" if len(a) > 9 else "••••"

    @property
    def centre_name(self):
        from .tuya_config import DATA_CENTRES

        return DATA_CENTRES.get(self.data_centre, {}).get("name", "Custom address")

    def set_secret(self, secret):
        from .tuya_config import seal

        self.secret_sealed = seal(secret)

    def get_secret(self):
        from .tuya_config import unseal

        return unseal(self.secret_sealed)

    def to_config(self):
        from .tuya_config import SecretUnreadable, TuyaConfig

        secret, problem = "", ""
        try:
            secret = self.get_secret()
        except SecretUnreadable as exc:
            problem = str(exc)
        return TuyaConfig(
            access_id=self.access_id, access_secret=secret, endpoint=self.endpoint, mq_endpoint=self.mq_endpoint,
            mq_env=self.mq_env, poll_seconds=max(self.poll_seconds, 5), push_enabled=self.push_enabled,
            paused=self.is_paused, source="app", label=self.label, account_id=str(self.pk), problem=problem,
            active_since=self.active_since,
        )
