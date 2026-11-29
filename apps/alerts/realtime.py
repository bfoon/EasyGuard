"""Push events to browsers over Django Channels. Never raises: a broken
channel layer must not stop an alarm from being recorded and emailed."""
import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

log = logging.getLogger(__name__)

PLATFORM_GROUP = "platform"


def user_group(user_id):
    return f"user-{user_id}"


def _send(group, payload):
    try:
        layer = get_channel_layer()
        if layer is None:
            return
        async_to_sync(layer.group_send)(group, {"type": "eg.event", "payload": payload})
    except Exception as exc:  # noqa: BLE001
        log.warning("Realtime push to %s failed: %s", group, exc)


def push_to_user(user_id, payload):
    _send(user_group(user_id), payload)


def broadcast_incident(incident, action):
    payload = {"event": "incident", "action": action, "incident": incident.to_payload()}
    _send(incident.organization.group_name, payload)
    _send(PLATFORM_GROUP, payload)


def broadcast_branch_update(branch):
    payload = {
        "event": "branch", "branch": {
            "id": str(branch.id), "name": branch.name, "arm_state": branch.arm_state,
            "arm_label": branch.get_arm_state_display(),
        },
    }
    _send(branch.organization.group_name, payload)
    _send(PLATFORM_GROUP, payload)


def broadcast_device_update(device):
    payload = {
        "event": "device", "device": {
            "id": str(device.id), "name": device.name, "online": device.online, "battery": device.battery,
            "health": device.health(), "branch_id": str(device.branch_id),
        },
    }
    _send(device.branch.organization.group_name, payload)
    _send(PLATFORM_GROUP, payload)
