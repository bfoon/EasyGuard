import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("easyguard")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


app.conf.beat_schedule = {
    # ticks every 5 s; how often it really polls is set in the app (Tuya connection)
    "poll-tuya-devices": {"task": "apps.devices.tasks.tuya_poll_tick", "schedule": 5.0, "options": {"expires": 5}},
    "device-health-check": {"task": "apps.devices.tasks.check_device_health", "schedule": 60.0},
    "arm-schedules": {"task": "apps.devices.tasks.apply_arm_schedules", "schedule": 60.0},
    "escalation-sweep": {"task": "apps.alerts.tasks.sweep_escalations", "schedule": 20.0},
}
