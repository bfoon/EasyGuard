import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

log = logging.getLogger(__name__)


@shared_task(ignore_result=True)
def tuya_poll_tick():
    """Runs every 5 seconds and polls when the interval chosen in the app has passed."""
    from .tuya_config import DUE_KEY, get_config

    cfg = get_config()
    if cfg.usable and cache.add(DUE_KEY, 1, timeout=max(cfg.poll_seconds - 1, 1)):
        poll_tuya_devices()


@shared_task(ignore_result=True)
def poll_tuya_devices():
    from .models import Device
    from .services import ingest_status
    from .tuya import TuyaCloud, TuyaError
    from .tuya_config import get_config, note_poll

    cfg = get_config()
    if not cfg.usable:
        return
    cloud = TuyaCloud(config=cfg)
    if not cache.add("lock:poll_tuya", 1, timeout=max(cfg.poll_seconds, 120)):
        return  # previous poll still running
    try:
        try:
            cloud.token()
        except TuyaError as exc:  # refused as a whole: do not ask again for every device
            log.warning("Tuya sign-in failed: %s", exc)
            note_poll(cfg, error=exc)
            return
        devices = {d.tuya_device_id: d for d in Device.objects.filter(is_active=True, is_simulated=False)
                   .exclude(tuya_device_id="").select_related("branch__organization")}
        if not devices:
            note_poll(cfg)
            return
        failure = ""
        try:
            statuses = cloud.batch_status(devices.keys())
        except TuyaError as exc:
            log.warning("Batch status failed (%s) – falling back to per-device", exc)
            statuses = {}
            for tid in devices:
                try:
                    statuses[tid] = cloud.get_status(tid)
                except TuyaError as e:
                    log.warning("Status for %s failed: %s", tid, e)
                    failure = e
        note_poll(cfg, error="" if statuses else failure, responded=sum(1 for t in statuses if t in devices),
                  total=len(devices))
        for tid, status in statuses.items():
            dev = devices.get(tid)
            if dev is not None and status:
                was_offline = not dev.online
                ingest_status(dev, status, source="poll", online=True)
                if was_offline:
                    from apps.alerts.engine import device_back_online
                    from apps.alerts.realtime import broadcast_device_update

                    device_back_online(dev)
                    broadcast_device_update(dev)
    finally:
        cache.delete("lock:poll_tuya")


@shared_task(ignore_result=True)
def check_device_health():
    """Mark devices offline when they stop reporting and raise an alert."""
    from apps.alerts.engine import device_went_offline
    from apps.alerts.realtime import broadcast_device_update

    from .models import Device
    from .tuya_config import get_config

    cutoff = timezone.now() - timedelta(seconds=settings.DEVICE_OFFLINE_AFTER_SECONDS)
    stale = Device.objects.filter(is_active=True, online=True, last_seen__lt=cutoff, is_simulated=False)
    cfg = get_config()
    if cfg.paused or (cfg.active_since and cfg.active_since > cutoff):
        # paused, or just switched on: silence from Tuya devices says nothing about the devices yet
        stale = stale.filter(tuya_device_id="")
    for dev in stale.select_related("branch__organization"):
        dev.online = False
        dev.save(update_fields=["online"])
        broadcast_device_update(dev)
        device_went_offline(dev)


@shared_task(ignore_result=True)
def apply_arm_schedules():
    from apps.orgs.models import Branch

    from .services import set_branch_arm_state

    now = timezone.localtime()
    hhmm = now.strftime("%H:%M")
    for b in Branch.objects.filter(is_active=True).exclude(auto_arm_at=None, auto_disarm_at=None):
        key = f"armsched:{b.id}:{now:%Y%m%d%H%M}"
        if b.auto_arm_at and b.auto_arm_at.strftime("%H:%M") == hhmm and not b.is_armed:
            if cache.add(key, 1, 120):
                set_branch_arm_state(b, b.ARM_AWAY, reason="schedule")
        elif b.auto_disarm_at and b.auto_disarm_at.strftime("%H:%M") == hhmm and b.is_armed:
            if cache.add(key, 1, 120):
                set_branch_arm_state(b, b.ARM_DISARMED, reason="schedule")
