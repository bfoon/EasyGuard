"""
Real-time listener for the Tuya Cloud message service (Apache Pulsar over
WebSocket). Every device report is pushed here within ~1 s, which is much
faster than polling. Enable "Message Service" in your Tuya cloud project.
"""
import base64
import hashlib
import json
import logging
import time

from django.conf import settings
from django.core.management.base import BaseCommand

log = logging.getLogger("tuya.mq")


def _md5(s):
    return hashlib.md5(s.encode()).hexdigest()


def decrypt_payload(data_b64, access_secret, encrypt_model=""):
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import unpad

    key = access_secret[8:24].encode()
    raw = base64.b64decode(data_b64)

    def gcm():
        nonce, tag, ct = raw[:12], raw[-16:], raw[12:-16]
        return AES.new(key, AES.MODE_GCM, nonce=nonce).decrypt_and_verify(ct, tag).decode()

    if encrypt_model.lower() == "aes_gcm":
        return gcm()
    try:
        return unpad(AES.new(key, AES.MODE_ECB).decrypt(raw), AES.block_size).decode()
    except ValueError:
        return gcm()


def handle_message(body):
    from apps.alerts.engine import device_back_online, device_went_offline
    from apps.alerts.realtime import broadcast_device_update
    from apps.devices.models import Device
    from apps.devices.services import ingest_status

    dev_id = body.get("devId") or (body.get("bizData") or {}).get("devId")
    if not dev_id:
        return
    device = Device.objects.filter(tuya_device_id=dev_id, is_active=True).select_related("branch").first()
    if not device:
        return
    biz = body.get("bizCode")
    if biz == "online":
        device.online = True
        device.save(update_fields=["online"])
        device_back_online(device)
        broadcast_device_update(device)
        return
    if biz == "offline":
        device.online = False
        device.save(update_fields=["online"])
        broadcast_device_update(device)
        device_went_offline(device)
        return
    status = {s["code"]: s.get("value") for s in body.get("status", []) if "code" in s}
    if status:
        incidents = ingest_status(device, status, source="mq", online=True)
        if incidents:
            log.warning("Tuya push opened %s", ", ".join(i.ref for i in incidents))


class Command(BaseCommand):
    help = "Listen for real-time Smart Life / Tuya device events (Pulsar message service)."

    def handle(self, *args, **o):
        import websocket

        access_id, secret = settings.TUYA_ACCESS_ID, settings.TUYA_ACCESS_SECRET
        if not (access_id and secret):
            self.stderr.write("TUYA_ACCESS_ID / TUYA_ACCESS_SECRET not set")
            return
        env = settings.TUYA_MQ_ENV
        suffix = "-test" if env == "event-test" else ""
        url = (f"{settings.TUYA_MQ_ENDPOINT.rstrip('/')}/ws/v2/consumer/persistent/{access_id}/out/{env}/"
               f"{access_id}-sub{suffix}?ackTimeoutMillis=3000&subscriptionType=Failover")
        password = _md5(access_id + _md5(secret))[8:24]
        backoff = 1

        def on_message(ws, message):
            try:
                msg = json.loads(message)
                ws.send(json.dumps({"messageId": msg.get("messageId")}))  # ack
                payload = json.loads(base64.b64decode(msg.get("payload", "")).decode() or "{}")
                data = payload.get("data")
                model = (msg.get("properties") or {}).get("em", "") or payload.get("encryptModel", "")
                body = json.loads(decrypt_payload(data, secret, model)) if isinstance(data, str) else data or {}
                handle_message(body)
            except Exception:  # noqa: BLE001
                log.exception("Failed to process Tuya message")

        while True:
            self.stdout.write(f"Connecting to {settings.TUYA_MQ_ENDPOINT} ({env})…")
            ws = websocket.WebSocketApp(url, header={"username": access_id, "password": password},
                                        on_message=on_message,
                                        on_open=lambda w: self.stdout.write(self.style.SUCCESS("Tuya MQ connected")),
                                        on_error=lambda w, e: log.warning("Tuya MQ error: %s", e))
            ws.run_forever(ping_interval=30, ping_timeout=10)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
