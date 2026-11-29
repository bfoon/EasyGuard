from datetime import time

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand

from apps.alerts.models import Authority
from apps.devices.models import Device
from apps.devices.services import apply_recommended_rules
from apps.orgs.models import Branch, Membership, Organization

BRANCHES = [
    ("Banjul HQ", "BJL", "BJL", 13.4549, -16.5790, "Independence Drive, Banjul"),
    ("Serrekunda Market", "SKD", "KM", 13.4380, -16.6781, "Sayerr Jobe Avenue, Serrekunda"),
    ("Brikama", "BRK", "WCR", 13.2713, -16.6466, "Brikama town centre"),
    ("Farafenni", "FRF", "NBR", 13.5667, -15.6000, "Trans-Gambia Highway, Farafenni"),
    ("Basse", "BSE", "URR", 13.3100, -14.2140, "Basse Santa Su"),
]
DEVICES = [
    ("Alarm panel", "alarm_hub", "Reception"),
    ("Front door contact", "door_contact", "Main entrance"),
    ("Vault motion", "motion_pir", "Strong room"),
    ("Kitchen smoke", "smoke", "Staff kitchen"),
    ("Teller panic button", "panic_button", "Teller 1"),
    ("Outdoor siren", "siren", "Roof"),
]


class Command(BaseCommand):
    help = "Create a demo client with branches across The Gambia, simulated devices and users."

    def add_arguments(self, parser):
        parser.add_argument("--password", default="EasyGuard!2026")

    def handle(self, *args, **opts):
        call_command("seed_gambia")
        User = get_user_model()
        pw = opts["password"]

        def mk(username, first, last, staff=False, superuser=False, phone=""):
            u, created = User.objects.get_or_create(username=username, defaults={
                "first_name": first, "last_name": last, "email": f"{username}@example.gm"})
            if created:
                u.set_password(pw)
                u.is_staff = superuser
                u.is_superuser = superuser
                u.save()
            u.profile.is_platform_staff = staff
            u.profile.phone = phone
            u.profile.save()
            return u

        mk("admin", "Control", "Room", staff=True, superuser=True, phone="+2207000001")
        mk("operator", "Awa", "Jallow", staff=True, phone="+2207000002")
        owner = mk("owner", "Lamin", "Ceesay", phone="+2207000003")
        manager = mk("manager", "Fatou", "Sowe", phone="+2207000004")
        responder = mk("responder", "Ebrima", "Touray", phone="+2207000005")
        viewer = mk("viewer", "Isatou", "Njie")

        org, _ = Organization.objects.get_or_create(name="Demo Trust Bank", defaults={
            "sector": "Banking", "contact_email": "security@demotrust.example.gm", "contact_phone": "+2204400000"})
        for i, (name, code, region, lat, lng, addr) in enumerate(BRANCHES):
            b, _ = Branch.objects.get_or_create(organization=org, name=name, defaults={
                "code": code, "region": region, "latitude": lat, "longitude": lng, "address": addr,
                "contact_phone": f"+22044000{i:02d}", "opens_at": time(8, 0), "closes_at": time(17, 0),
                "auto_arm_at": time(19, 0), "auto_disarm_at": time(7, 30),
                "arm_state": Branch.ARM_AWAY if i % 2 == 0 else Branch.ARM_DISARMED,
            })
            for j, (dname, cat, zone) in enumerate(DEVICES):
                d, created = Device.objects.get_or_create(branch=b, name=dname, defaults={
                    "category": cat, "zone": zone, "is_simulated": True, "online": True, "battery": 90 - j * 7,
                    "latitude": lat + 0.0004 * (j - 2), "longitude": lng + 0.0005 * (j - 2),
                })
                if created:
                    apply_recommended_rules(d)

        for u, role, dispatch in ((owner, "owner", True), (manager, "manager", True),
                                  (responder, "responder", False), (viewer, "viewer", False)):
            m, _ = Membership.objects.get_or_create(user=u, organization=org, defaults={"role": role})
            m.can_dispatch_authorities = dispatch
            m.is_on_call = role == "responder"
            m.can_arm_disarm = role in ("owner", "manager")
            m.save()

        demo_auth = [
            ("DEMO Kanifing police post (replace with real number)", "police", 13.4440, -16.6750, "+2207100001"),
            ("DEMO Banjul fire station (replace)", "fire", 13.4560, -16.5770, "+2207100002"),
            ("DEMO Brikama police (replace)", "police", 13.2740, -16.6490, "+2207100003"),
        ]
        for name, kind, lat, lng, phone in demo_auth:
            Authority.objects.get_or_create(name=name, defaults={
                "kind": kind, "latitude": lat, "longitude": lng, "phone": phone, "sms_number": phone,
                "notes": "Demo data – replace with verified station contacts."})
        Authority.objects.get_or_create(name="Demo Trust guard force", organization=org, defaults={
            "kind": "private_security", "phone": "+2207200000", "sms_number": "+2207200000",
            "email": "guards@demotrust.example.gm", "latitude": 13.4420, "longitude": -16.6700})

        self.stdout.write(self.style.SUCCESS(
            f"Demo ready. Users: admin, operator, owner, manager, responder, viewer – password: {pw}"))
