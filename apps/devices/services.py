import logging

from django.utils import timezone

from .models import Device, DeviceCommand, DeviceEvent, TriggerRule
from .tuya import TuyaCloud, TuyaError

log = logging.getLogger(__name__)

BATTERY_CODES = ("battery_percentage", "va_battery", "residual_electricity", "battery_value")


def ingest_status(device, status, source="poll", online=None):
    """Store a status update from any source and run the alarm engine on
    data-points that changed. Returns list of incidents opened/updated."""
    from apps.alerts.engine import evaluate_device_change

    if not isinstance(status, dict):
        return []
    previous = dict(device.last_status or {})
    changes = {k: v for k, v in status.items() if previous.get(k) != v}
    merged = {**previous, **status}

    device.last_status = merged
    device.last_seen = timezone.now()
    if online is not None:
        device.online = online
    elif source != "sim":
        device.online = True
    for code in BATTERY_CODES:
        if code in merged:
            try:
                device.battery = int(merged[code])
            except (TypeError, ValueError):
                pass
            break
    if merged.get("battery_state") == "low" and device.battery is None:
        device.battery = 10
    device.save(update_fields=["last_status", "last_seen", "online", "battery"])

    # keep branch arm-state in sync with the hub panel
    if device.category == Device.HUB and device.arm_code and device.arm_code in changes:
        _sync_branch_arm_from_hub(device, changes[device.arm_code])

    if not changes:
        return []
    DeviceEvent.objects.create(device=device, source=source, changes=changes)
    return evaluate_device_change(device, previous, changes, source=source)


def _sync_branch_arm_from_hub(device, value):
    reverse = {str(v): k for k, v in device.effective_arm_values().items()}
    state = reverse.get(str(value))
    if state and state != device.branch.arm_state:
        branch = device.branch
        branch.arm_state = state
        branch.arm_state_changed_at = timezone.now()
        branch.save(update_fields=["arm_state", "arm_state_changed_at"])
        from apps.alerts.realtime import broadcast_branch_update

        broadcast_branch_update(branch)


def sync_device(device):
    """Pull info, data-point specification and status from the Tuya cloud."""
    if not device.is_tuya:
        return False, "Not a Tuya device"
    cloud = TuyaCloud()
    try:
        info = cloud.get_device(device.tuya_device_id) or {}
        spec = cloud.get_specification(device.tuya_device_id) or {}
        status = cloud.get_status(device.tuya_device_id)
    except TuyaError as exc:
        return False, str(exc)
    caps = []
    seen = set()
    for kind in ("status", "functions"):
        for item in spec.get(kind, []) or []:
            code = item.get("code")
            if not code:
                continue
            if code in seen:
                for c in caps:
                    if c["code"] == code:
                        c["writable"] = c["writable"] or kind == "functions"
                continue
            seen.add(code)
            caps.append({
                "code": code, "type": item.get("type"), "values": item.get("values"),
                "writable": kind == "functions",
            })
    device.capabilities = caps
    device.product_name = info.get("product_name", device.product_name) or device.product_name
    device.model = info.get("model", device.model) or device.model
    device.last_synced_at = timezone.now()
    device.save(update_fields=["capabilities", "product_name", "model", "last_synced_at"])
    ingest_status(device, status, source="poll", online=bool(info.get("online", True)))
    return True, f"Synced {len(caps)} data-points"


def send_command(device, code, value, user=None, reason=""):
    cmd = DeviceCommand(device=device, user=user, code=code, value=value, reason=reason[:200])
    if device.is_simulated or not device.tuya_device_id:
        cmd.success = True
        cmd.response = {"simulated": True}
        cmd.save()
        ingest_status(device, {code: value}, source="command")
        return True, "Simulated command applied"
    try:
        result = TuyaCloud().send_commands(device.tuya_device_id, [{"code": code, "value": value}])
        cmd.success = bool(result) if result is not None else True
        cmd.response = {"result": result}
        msg = "Command sent"
    except TuyaError as exc:
        cmd.success = False
        cmd.response = {"error": str(exc), "code": exc.code}
        msg = f"Command failed: {exc}"
    cmd.save()
    return cmd.success, msg


def set_branch_arm_state(branch, state, user=None, reason="manual"):
    """Arm/disarm every hub in a branch; falls back to a virtual state when
    the branch has no hub (rules still honour it)."""
    results = []
    for hub in branch.devices.filter(category=Device.HUB, is_active=True):
        value = hub.effective_arm_values().get(state)
        if value is None or not hub.arm_code:
            continue
        ok, msg = send_command(hub, hub.arm_code, value, user=user, reason=f"arm:{state} ({reason})")
        results.append((hub, ok, msg))
    branch.arm_state = state
    branch.arm_state_changed_at = timezone.now()
    branch.save(update_fields=["arm_state", "arm_state_changed_at"])
    from apps.alerts.realtime import broadcast_branch_update

    broadcast_branch_update(branch)
    return results


def set_branch_sirens(branch, on, user=None, reason=""):
    results = []
    for dev in branch.devices.filter(is_active=True, category__in=["siren", Device.HUB]).exclude(siren_code=""):
        if dev.category == Device.HUB and dev.siren_code not in (dev.capability_codes() or [dev.siren_code]):
            continue
        results.append((dev, *send_command(dev, dev.siren_code, bool(on), user=user, reason=reason)))
    return results


def apply_recommended_rules(device, policy=None):
    from apps.core.constants import RECOMMENDED_RULES

    created = 0
    templates = RECOMMENDED_RULES.get(device.category, []) + RECOMMENDED_RULES["_common"]
    caps = set(device.capability_codes())
    for name, code, op, value, alert_type, severity, schedule in templates:
        if caps and code not in caps:
            continue
        if device.rules.filter(dp_code=code, operator=op, value=value).exists():
            continue
        TriggerRule.objects.create(
            device=device, name=name, dp_code=code, operator=op, value=value, alert_type=alert_type,
            severity=severity, schedule=schedule, policy=policy,
            sound_siren=alert_type in ("intrusion", "fire", "gas"),
            is_silent=alert_type == "duress",
        )
        created += 1
    return created
