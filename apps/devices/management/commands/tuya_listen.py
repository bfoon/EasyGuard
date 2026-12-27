"""
Real-time listener for the Tuya Cloud message service (Apache Pulsar over
WebSocket). Every device report is pushed here within ~1 s, which is much
faster than polling. Enable "Message Service" in your Tuya cloud project.
"""
import base64
import hashlib
import json
import logging
import threading
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections, connection

from apps.devices.tuya_config import get_config, note_listener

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
        """Follows the account chosen in the app: waits while there is none and
        reconnects by itself when it is changed, paused or resumed."""
        backoff, last_wait = 1, None
        while True:
            try:
                close_old_connections()
                cfg = get_config()
            except Exception as exc:  # noqa: BLE001 - database not ready yet
                log.warning("Cannot read the Tuya connection: %s", exc)
                time.sleep(5)
                continue
            if not cfg.wants_push:
                if last_wait != cfg.fingerprint:
                    self.stdout.write("Waiting: no Tuya account with real-time push is active")
                    last_wait = cfg.fingerprint
                note_listener("waiting", fp=cfg.fingerprint)
                time.sleep(5)
                continue
            last_wait = None
            backoff = 1 if self.listen(cfg) else min(backoff * 2, 60)
            self.pause(backoff, cfg.fingerprint)

    def pause(self, seconds, fingerprint):
        """Wait before the next try, but not when the account was changed meanwhile."""
        end = time.time() + seconds
        while time.time() < end:
            time.sleep(min(5, max(end - time.time(), 0)))
            try:
                if get_config().fingerprint != fingerprint:
                    return
            except Exception:  # noqa: BLE001
                return

    def listen(self, cfg):
        """One connection, until it drops or the account changes. True if it was up."""
        import websocket

        access_id, secret, env, fp = cfg.access_id, cfg.access_secret, cfg.mq_env, cfg.fingerprint
        suffix = "-test" if env == "event-test" else ""
        url = (f"{cfg.mq_endpoint.rstrip('/')}/ws/v2/consumer/persistent/{access_id}/out/{env}/"
               f"{access_id}-sub{suffix}?ackTimeoutMillis=3000&subscriptionType=Failover")
        password = _md5(access_id + _md5(secret))[8:24]
        seen = {"up": False, "state": "connecting", "detail": ""}
        done = threading.Event()

        def mark(state, detail=""):
            seen.update(state=state, detail=detail)
            note_listener(state, detail, fp)

        def on_open(ws):
            seen["up"] = True
            mark("connected")
            self.stdout.write(self.style.SUCCESS("Tuya MQ connected"))

        def on_error(ws, error):
            log.warning("Tuya MQ error: %s", error)
            mark("error", error)

        def on_message(ws, message):
            try:
                msg = json.loads(message)
                ws.send(json.dumps({"messageId": msg.get("messageId")}))  # ack
                payload = json.loads(base64.b64decode(msg.get("payload", "")).decode() or "{}")
                data = payload.get("data")
                model = (msg.get("properties") or {}).get("em", "") or payload.get("encryptModel", "")
                body = json.loads(decrypt_payload(data, secret, model)) if isinstance(data, str) else data or {}
                close_old_connections()
                handle_message(body)
            except Exception:  # noqa: BLE001
                log.exception("Failed to process Tuya message")

        ws = websocket.WebSocketApp(url, header={"username": access_id, "password": password},
                                    on_message=on_message, on_open=on_open, on_error=on_error)

        def watch():
            try:
                while not done.wait(5):
                    note_listener(seen["state"], seen["detail"], fp)
                    try:
                        close_old_connections()
                        changed = get_config().fingerprint != fp
                    except Exception:  # noqa: BLE001 - keep listening while the database is away
                        continue
                    if changed:
                        self.stdout.write("The Tuya account was changed: reconnecting")
                        ws.close()
                        return
            finally:
                connection.close()

        self.stdout.write(f"Connecting to {cfg.mq_endpoint} ({env}) as {cfg.label}…")
        note_listener("connecting", fp=fp)
        threading.Thread(target=watch, daemon=True).start()
        try:
            ws.run_forever(ping_interval=30, ping_timeout=10)
        finally:
            done.set()
        if seen["state"] == "connected":
            note_listener("connecting", fp=fp)
        return seen["up"]
