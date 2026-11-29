import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("easyguard")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


def _poll_seconds():
    try:
        return float(os.environ.get("TUYA_POLL_SECONDS", "15"))
    except ValueError:
        return 15.0


app.conf.beat_schedule = {
    "poll-tuya-devices": {"task": "apps.devices.tasks.poll_tuya_devices", "schedule": _poll_seconds()},
    "device-health-check": {"task": "apps.devices.tasks.check_device_health", "schedule": 60.0},
    "arm-schedules": {"task": "apps.devices.tasks.apply_arm_schedules", "schedule": 60.0},
    "escalation-sweep": {"task": "apps.alerts.tasks.sweep_escalations", "schedule": 20.0},
}
