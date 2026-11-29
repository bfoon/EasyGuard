import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.text import slugify


class Organization(models.Model):
    """A client business monitored by the platform (e.g. a bank, NGO, hotel)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=160)
    slug = models.SlugField(max_length=180, unique=True)
    sector = models.CharField(max_length=80, blank=True)
    contact_name = models.CharField(max_length=120, blank=True)
    contact_email = models.EmailField(blank=True)
    contact_phone = models.CharField(max_length=40, blank=True)
    address = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name)[:150] or "org"
            slug, n = base, 1
            while Organization.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                n += 1
                slug = f"{base}-{n}"
            self.slug = slug
        super().save(*args, **kwargs)

    @property
    def group_name(self):
        return f"org-{self.id.hex}"


class Branch(models.Model):
    REGIONS = [
        ("BJL", "Banjul"),
        ("KM", "Kanifing Municipality"),
        ("WCR", "West Coast Region"),
        ("NBR", "North Bank Region"),
        ("LRR", "Lower River Region"),
        ("CRR", "Central River Region"),
        ("URR", "Upper River Region"),
    ]
    ARM_DISARMED = "disarmed"
    ARM_AWAY = "armed_away"
    ARM_HOME = "armed_home"
    ARM_STATES = [(ARM_DISARMED, "Disarmed"), (ARM_AWAY, "Armed (away)"), (ARM_HOME, "Armed (home / stay)")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="branches")
    name = models.CharField(max_length=160)
    code = models.CharField(max_length=30, blank=True)
    region = models.CharField(max_length=4, choices=REGIONS, default="KM")
    address = models.CharField(max_length=255, blank=True)
    landmark = models.CharField(max_length=255, blank=True, help_text="Directions for responders, e.g. 'opposite Westfield clinic'")
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    contact_name = models.CharField(max_length=120, blank=True)
    contact_phone = models.CharField(max_length=40, blank=True)
    guard_on_site = models.BooleanField(default=False)
    guard_phone = models.CharField(max_length=40, blank=True)
    opens_at = models.TimeField(null=True, blank=True)
    closes_at = models.TimeField(null=True, blank=True)
    auto_arm_at = models.TimeField(null=True, blank=True, help_text="Arm hub devices automatically at this time")
    auto_disarm_at = models.TimeField(null=True, blank=True)
    arm_state = models.CharField(max_length=12, choices=ARM_STATES, default=ARM_DISARMED)
    arm_state_changed_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["organization__name", "name"]
        verbose_name_plural = "branches"

    def __str__(self):
        return f"{self.organization.name} — {self.name}"

    @property
    def has_location(self):
        return self.latitude is not None and self.longitude is not None

    @property
    def is_armed(self):
        return self.arm_state != self.ARM_DISARMED

    def is_open_now(self):
        if not (self.opens_at and self.closes_at):
            return None
        now = timezone.localtime().time()
        if self.opens_at <= self.closes_at:
            return self.opens_at <= now <= self.closes_at
        return now >= self.opens_at or now <= self.closes_at

    def maps_url(self):
        if not self.has_location:
            return ""
        return f"https://www.google.com/maps?q={self.latitude},{self.longitude}"


class Membership(models.Model):
    """Gives a user access to an organization. Business users can monitor
    and respond; device configuration stays with platform staff."""

    OWNER = "owner"
    MANAGER = "manager"
    RESPONDER = "responder"
    VIEWER = "viewer"
    ROLES = [
        (OWNER, "Owner — full monitoring, can invite responders"),
        (MANAGER, "Manager — respond and dispatch"),
        (RESPONDER, "Responder — acknowledge, respond, add notes"),
        (VIEWER, "Viewer — read-only monitoring"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships")
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=12, choices=ROLES, default=RESPONDER)
    branches = models.ManyToManyField(Branch, blank=True, related_name="memberships",
                                      help_text="Leave empty for access to all branches")
    can_dispatch_authorities = models.BooleanField(default=False)
    can_arm_disarm = models.BooleanField(default=False)
    is_on_call = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "organization")
        ordering = ["organization__name", "role"]

    def __str__(self):
        return f"{self.user} @ {self.organization} ({self.role})"

    @property
    def can_respond(self):
        return self.role in (self.OWNER, self.MANAGER, self.RESPONDER)

    @property
    def may_dispatch(self):
        return self.role in (self.OWNER, self.MANAGER) or self.can_dispatch_authorities

    def covers_branch(self, branch):
        ids = list(self.branches.values_list("id", flat=True))
        return not ids or branch.id in ids
