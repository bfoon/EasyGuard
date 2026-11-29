from django.core.management.base import BaseCommand

from apps.alerts.models import Authority, EscalationPolicy, EscalationStep

NATIONAL = [
    ("Gambia Police Force – national emergency 117", "police", "117"),
    ("Gambia Fire & Rescue Service – 118", "fire", "118"),
    ("National Ambulance Service – 116", "ambulance", "116"),
]


class Command(BaseCommand):
    help = "Seed national emergency lines and default escalation policies (idempotent)."

    def handle(self, *args, **opts):
        for name, kind, phone in NATIONAL:
            Authority.objects.get_or_create(
                name=name, organization=None,
                defaults={"kind": kind, "phone": phone, "is_national_line": True, "available_24_7": True,
                          "notes": "National short code – dial manually; add station mobiles for SMS/voice."},
            )
        police = Authority.objects.get(name=NATIONAL[0][0])
        fire = Authority.objects.get(name=NATIONAL[1][0])
        amb = Authority.objects.get(name=NATIONAL[2][0])

        if not EscalationPolicy.objects.filter(organization__isnull=True).exists():
            p = EscalationPolicy.objects.create(
                name="Standard intrusion", is_default=True, alert_types=["intrusion", "tamper", "other"],
                description="Branch team first, then owners and our control room, then police.",
                require_two_person_cancel=False,
            )
            s = EscalationStep.objects.create(policy=p, order=1, name="Branch team", delay_seconds=0,
                                              only_if_unacknowledged=False,
                                              target_roles=["on_call", "responder", "manager"],
                                              channels=["in_app", "email", "sms"])
            s = EscalationStep.objects.create(policy=p, order=2, name="Owners + control room", delay_seconds=90,
                                              target_roles=["owner", "manager", "platform"],
                                              channels=["in_app", "email", "sms", "voice"])
            s = EscalationStep.objects.create(policy=p, order=3, name="Police", delay_seconds=180,
                                              target_roles=["platform", "owner"], channels=["in_app", "sms"],
                                              authority_channels=["sms", "voice"], sound_siren=True)
            s.authorities.add(police)

            p = EscalationPolicy.objects.create(
                name="Life safety (fire, gas, panic)", alert_types=["fire", "gas", "panic", "duress", "medical"],
                description="Everyone at once, authorities after 60 s without acknowledgement. Two-person cancel.",
                require_two_person_cancel=True,
            )
            EscalationStep.objects.create(policy=p, order=1, name="Everyone now", delay_seconds=0,
                                          only_if_unacknowledged=False,
                                          target_roles=["on_call", "responder", "manager", "owner", "platform"],
                                          channels=["in_app", "email", "sms", "voice", "whatsapp"])
            s = EscalationStep.objects.create(policy=p, order=2, name="Emergency services", delay_seconds=60,
                                              target_roles=["platform"], channels=["in_app"],
                                              authority_channels=["sms", "voice", "email"])
            s.authorities.add(fire, amb, police)

            p = EscalationPolicy.objects.create(
                name="Technical (offline, battery, flood)", alert_types=["offline", "power", "flood"],
                description="Notify the branch and our technicians; no authorities.",
                require_resolution_note=False,
            )
            EscalationStep.objects.create(policy=p, order=1, name="Technicians", delay_seconds=0,
                                          only_if_unacknowledged=False, target_roles=["responder", "platform"],
                                          channels=["in_app", "email"])
            EscalationStep.objects.create(policy=p, order=2, name="Managers", delay_seconds=900,
                                          target_roles=["manager", "owner"], channels=["in_app", "email", "sms"])
        self.stdout.write(self.style.SUCCESS("Gambia emergency lines and default policies ready."))
