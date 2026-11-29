import time

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Development loop (no Redis/Celery): poll Tuya, check health and run escalations."

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=int, default=10)

    def handle(self, *args, **o):
        from apps.alerts.tasks import sweep_escalations
        from apps.devices.tasks import apply_arm_schedules, check_device_health, poll_tuya_devices

        self.stdout.write(self.style.SUCCESS(f"Monitoring every {o['interval']}s – Ctrl+C to stop"))
        tick = 0
        while True:
            try:
                poll_tuya_devices()
                sweep_escalations()
                if tick % 6 == 0:
                    check_device_health()
                    apply_arm_schedules()
            except Exception as exc:  # noqa: BLE001
                self.stderr.write(f"monitor error: {exc}")
            tick += 1
            time.sleep(o["interval"])
