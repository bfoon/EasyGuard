import json

from django.core.management.base import BaseCommand, CommandError

from apps.devices.models import Device
from apps.devices.services import ingest_status

DEFAULTS = {
    "door_contact": ("doorcontact_state", True),
    "motion_pir": ("pir", "pir"),
    "smoke": ("smoke_sensor_status", "alarm"),
    "gas": ("gas_sensor_status", "alarm"),
    "water_leak": ("watersensor_state", "alarm"),
    "panic_button": ("sos_state", True),
    "alarm_hub": ("master_mode", "sos"),
}


class Command(BaseCommand):
    help = "Fire a data-point on a device as if it came from Smart Life. Example: simulate_alarm --name 'Front door'"

    def add_arguments(self, parser):
        parser.add_argument("--device", help="Device UUID or Tuya id")
        parser.add_argument("--name", help="Device name (contains)")
        parser.add_argument("--code")
        parser.add_argument("--value", help="JSON value, e.g. true, \"alarm\", 42")
        parser.add_argument("--reset", action="store_true", help="Send the 'normal' value instead")

    def handle(self, *args, **o):
        qs = Device.objects.all()
        if o["device"]:
            dev = qs.filter(tuya_device_id=o["device"]).first() or qs.filter(pk=o["device"]).first()
        elif o["name"]:
            dev = qs.filter(name__icontains=o["name"]).first()
        else:
            dev = qs.filter(category="door_contact").first()
        if not dev:
            raise CommandError("Device not found")
        code, value = DEFAULTS.get(dev.category, (None, None))
        code = o["code"] or code
        if o["value"] is not None:
            try:
                value = json.loads(o["value"])
            except ValueError:
                value = o["value"]
        if o["reset"]:
            value = False if isinstance(value, bool) else "normal"
        if not code:
            raise CommandError("Pass --code for this device category")
        incidents = ingest_status(dev, {code: value}, source="sim")
        self.stdout.write(f"{dev}: {code}={value!r} -> " + (", ".join(i.ref for i in incidents) or "no incident"))
