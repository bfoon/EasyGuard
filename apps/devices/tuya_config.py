"""
Which Tuya account EasyGuard uses, and how well it is doing.

The account is chosen in the app (Configure > Tuya connection). While none is
active there, the TUYA_* values of .env are used, exactly as before. Every
request, poll and push connection asks get_config(), so a change made in the
app works at once in all containers - no restart.
"""
import base64
import hashlib
import logging
import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache

log = logging.getLogger(__name__)

# Addresses from Tuya's own client library (tuya-connector-python). It lists no push
# address for the two Azure centres: they work by polling unless one is typed in.
DATA_CENTRES = {
    "eu": {"name": "Central Europe", "place": "Frankfurt", "endpoint": "https://openapi.tuyaeu.com",
           "mq": "wss://mqe.tuyaeu.com:8285/", "hint": "Usual for The Gambia and West Africa"},
    "weaz": {"name": "Western Europe", "place": "Amsterdam", "endpoint": "https://openapi-weaz.tuyaeu.com",
             "mq": "", "hint": "Polling only"},
    "us": {"name": "Western America", "place": "Oregon", "endpoint": "https://openapi.tuyaus.com",
           "mq": "wss://mqe.tuyaus.com:8285/", "hint": ""},
    "ueaz": {"name": "Eastern America", "place": "Virginia", "endpoint": "https://openapi-ueaz.tuyaus.com",
             "mq": "", "hint": "Polling only"},
    "in": {"name": "India", "place": "Mumbai", "endpoint": "https://openapi.tuyain.com",
           "mq": "wss://mqe.tuyain.com:8285/", "hint": ""},
    "cn": {"name": "China", "place": "Shanghai", "endpoint": "https://openapi.tuyacn.com",
           "mq": "wss://mqe.tuyacn.com:8285/", "hint": ""},
}
CUSTOM = "custom"
TRIAL_CALLS = 26000  # IoT Core trial edition, API calls per month
BATCH = 20  # devices per status call

HEALTH_KEY, LISTENER_KEY, DUE_KEY = "tuya:health", "tuya:listener", "tuya:poll_due"


# ===================================================================== secret at rest
class SecretUnreadable(Exception):
    pass


def _key():
    return hashlib.sha256(b"easyguard.tuya.v1:" + settings.SECRET_KEY.encode()).digest()


def seal(text):
    from Crypto.Cipher import AES

    c = AES.new(_key(), AES.MODE_GCM)
    ct, tag = c.encrypt_and_digest(text.encode())
    return "v1:" + base64.b64encode(c.nonce + tag + ct).decode()


def unseal(sealed):
    from Crypto.Cipher import AES

    try:
        raw = base64.b64decode(sealed.removeprefix("v1:"))
        return AES.new(_key(), AES.MODE_GCM, nonce=raw[:16]).decrypt_and_verify(raw[32:], raw[16:32]).decode()
    except Exception as exc:  # noqa: BLE001
        raise SecretUnreadable("The saved Access Secret cannot be read. DJANGO_SECRET_KEY has changed since "
                               "it was saved: enter the Access Secret again.") from exc


# ===================================================================== the account in use
@dataclass(frozen=True)
class TuyaConfig:
    access_id: str = ""
    access_secret: str = ""
    endpoint: str = ""
    mq_endpoint: str = ""
    mq_env: str = "event"
    poll_seconds: int = 15
    push_enabled: bool = True
    paused: bool = False
    source: str = "env"  # "env" or "app"
    label: str = ""
    account_id: str = ""
    problem: str = ""
    active_since: object = None

    @property
    def has_credentials(self):
        return bool(self.access_id and self.access_secret)

    @property
    def usable(self):
        return self.has_credentials and not self.paused and not self.problem

    @property
    def wants_push(self):
        return bool(self.usable and self.push_enabled and self.mq_endpoint)

    @property
    def fingerprint(self):
        """Changes whenever a running connection has to be made again."""
        parts = (self.access_id, self.access_secret, self.endpoint, self.mq_endpoint, self.mq_env,
                 self.push_enabled, self.paused, self.problem)
        return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:16]


def env_config():
    return TuyaConfig(
        access_id=settings.TUYA_ACCESS_ID, access_secret=settings.TUYA_ACCESS_SECRET,
        endpoint=settings.TUYA_ENDPOINT, mq_endpoint=settings.TUYA_MQ_ENDPOINT, mq_env=settings.TUYA_MQ_ENV,
        poll_seconds=max(settings.TUYA_POLL_SECONDS, 5), source="env", label="Server file (.env)",
    )


def get_config():
    from .models import TuyaAccount

    account = TuyaAccount.objects.filter(is_active=True).first()
    return account.to_config() if account else env_config()


def centre_of(endpoint):
    endpoint = (endpoint or "").rstrip("/")
    return next((k for k, d in DATA_CENTRES.items() if d["endpoint"] == endpoint), CUSTOM)


def monthly_calls(devices, poll_seconds):
    return math.ceil(max(devices, 1) / BATCH) * math.ceil(30 * 86400 / max(poll_seconds, 1))


# ===================================================================== health (shared through the cache)
def _get(key):
    try:
        return cache.get(key) or {}
    except Exception:  # noqa: BLE001 - a broken cache must not break the page
        return {}


def _set(key, value, timeout=None):
    try:
        cache.set(key, value, timeout)
    except Exception:  # noqa: BLE001
        log.warning("Could not store %s", key)


def note_poll(cfg, error="", responded=0, total=0):
    now = time.time()
    old = _get(HEALTH_KEY)
    if old.get("fp") != cfg.fingerprint:
        old = {}
    if error:
        new = {**old, "error": str(error)[:300], "failing_since": old.get("failing_since") or now, "at": now}
    else:
        new = {"ok_at": now, "at": now, "responded": responded, "total": total}
    _set(HEALTH_KEY, {**new, "fp": cfg.fingerprint})


def note_listener(state, detail="", fp=""):
    _set(LISTENER_KEY, {"state": state, "detail": str(detail)[:200], "fp": fp, "at": time.time()}, 60)


def poll_now():
    """Forget the timer so that the next tick (within 5 seconds) polls."""
    try:
        cache.delete(DUE_KEY)
    except Exception:  # noqa: BLE001
        pass


def connection_state(cfg=None):
    """What the page, the banner and the live refresh show."""
    cfg = cfg or get_config()
    h, now = _get(HEALTH_KEY), time.time()
    if h.get("fp") != cfg.fingerprint:
        h = {}

    def out(level, title, detail=""):
        return {"level": level, "title": title, "detail": detail, "responded": h.get("responded"),
                "total": h.get("total"), "ago": int(now - h["ok_at"]) if h.get("ok_at") else None,
                "push": push_state(cfg)}

    if cfg.problem:
        return out("bad", "Access Secret unreadable", cfg.problem)
    if not cfg.has_credentials:
        return out("idle", "Not connected", "Add your Tuya account to receive real alarms.")
    if cfg.paused:
        return out("warn", "Paused", "Real devices are not watched and sirens cannot be switched on.")
    if h.get("error"):
        return out("bad", "Connection failing", h["error"])
    if not h:
        since = cfg.active_since.timestamp() if cfg.active_since else None
        if since and now - since < 90:
            return out("warn", "Connecting…", "The first check runs within a few seconds.")
        return out("warn", "No check seen yet", "If this stays, the worker and beat containers are not running.")
    if now - h["at"] > max(cfg.poll_seconds * 3, 120):
        return out("bad", "Checks have stopped", "The worker or beat container is not running.")
    return out("ok", "Connected", "")


def push_state(cfg):
    if not cfg.usable:
        return {"level": "idle", "title": "Off", "detail": ""}
    if not cfg.push_enabled:
        return {"level": "idle", "title": "Switched off", "detail": "Alarms arrive by polling only."}
    if not cfg.mq_endpoint:
        return {"level": "idle", "title": "Not offered here", "detail": "This data centre has no known push address."}
    p = _get(LISTENER_KEY)
    if not p:
        return {"level": "bad", "title": "Listener not running", "detail": "Start the tuya-listener container."}
    if p["state"] == "connected" and p.get("fp") == cfg.fingerprint:
        return {"level": "ok", "title": "Live", "detail": "Alarms arrive in about a second."}
    if p["state"] == "error":
        return {"level": "bad", "title": "Cannot connect",
                "detail": f"Is Message Service enabled in the Tuya project? ({p['detail']})"}
    return {"level": "warn", "title": "Connecting…", "detail": ""}


# ===================================================================== checks
def explain(exc):
    """What to do about a Tuya error, in words an administrator can act on."""
    code, text = str(getattr(exc, "code", "") or ""), str(exc).lower()
    if "quota" in text:
        return "The project has used up its monthly API calls. Extend the plan at Tuya, or check less often."
    if code == "1004" or "sign invalid" in text:
        return "The Access ID and Access Secret do not belong together. Copy both again from the project's Overview page."
    if code == "1013":
        return "The clock of the server is wrong. Correct its date and time."
    if code == "1114" or "ip(" in text:
        return "The project has an IP allowlist that does not include this server. Add the server or switch the list off."
    if code == "28841002":
        return "The project's cloud plan has expired. Renew or extend IoT Core at Tuya."
    if code == "28841105":
        return "The project is not subscribed to this API. Add IoT Core under Service API."
    if code == "1106" or "permission" in text:
        return "Wrong data centre, or IoT Core is not subscribed. Try “Find my data centre”."
    if "could not reach" in text:
        return "This server cannot reach Tuya. Check its internet connection, DNS and firewall."
    if code in ("1005", "2009", "1001") or "client" in text:
        return "Tuya does not know this Access ID in this data centre. Try “Find my data centre”."
    return ""


def cloud_for(access_id, secret, endpoint, timeout=8):
    from .tuya import TuyaCloud

    return TuyaCloud(access_id=access_id, access_secret=secret, endpoint=endpoint, timeout=timeout)


def run_checks(access_id, secret, endpoint):
    """Sign in, read the device list, and look for the devices registered here.
    Returns {"ok": signed in and allowed, "steps": [...]}."""
    from .models import Device
    from .tuya import TuyaError

    steps = []

    def add(state, title, detail="", fix=""):
        steps.append({"state": state, "title": title, "detail": detail, "fix": fix})

    cloud = cloud_for(access_id, secret, endpoint)
    try:
        cloud.token(force=True)
        add("ok", "Signed in to Tuya")
    except TuyaError as exc:
        lost = "could not reach" in str(exc).lower()
        add("fail", "Tuya not reached" if lost else "Sign-in refused", str(exc), explain(exc))
        return {"ok": False, "steps": steps}
    try:
        rows = cloud.list_devices(max_pages=1)
        more = len(rows) >= BATCH
        if rows:
            add("ok", f"{'At least ' if more else ''}{len(rows)} device{'s' if len(rows) != 1 else ''} in this project")
        else:
            add("warn", "No devices in this project yet", "",
                "In Tuya: Devices > Link App Account, then scan the code with the Smart Life app that owns the alarms.")
    except TuyaError as exc:
        add("fail", "Not allowed to read devices", str(exc), explain(exc))
        return {"ok": False, "steps": steps}

    mine = Device.objects.filter(is_active=True, is_simulated=False).exclude(tuya_device_id="")
    total = mine.count()
    if not total:
        add("skip", "No real devices registered in EasyGuard yet", "", "Use Import from Smart Life after connecting.")
        return {"ok": True, "steps": steps}
    sample = list(mine.order_by("?").values_list("tuya_device_id", flat=True)[:BATCH])
    try:
        found = sum(1 for k in cloud.batch_status(sample) if k in sample)
    except TuyaError as exc:
        found, why = 0, exc
    else:
        why = None
    scope = f"{found} of {len(sample)} registered devices" + (f" tried (you have {total})" if total > len(sample) else "")
    if found == len(sample):
        add("ok", f"This account sees {scope}")
    else:
        add("warn", f"This account sees only {scope}", str(why or ""),
            "The others would go offline in EasyGuard. Link their Smart Life account to this Tuya project first.")
    return {"ok": True, "steps": steps}


def find_centre(access_id, secret):
    """Try every data centre at the same time. Best match first."""
    from .tuya import TuyaError

    def attempt(item):
        key, dc = item
        res = {"key": key, "name": dc["name"], "place": dc["place"], "score": 0, "note": ""}
        cloud = cloud_for(access_id, secret, dc["endpoint"], timeout=6)
        try:
            cloud.token(force=True)
            res.update(score=1, note="Signs in, but may not read devices")
            n = len(cloud.list_devices(max_pages=1))
            res.update(score=3 if n else 2, note=f"{n}{'+' if n >= BATCH else ''} device(s)" if n else "Works, no devices")
        except TuyaError as exc:
            if not res["score"]:
                res["note"] = "No answer" if "could not reach" in str(exc).lower() else "Not here"
        return res

    with ThreadPoolExecutor(max_workers=len(DATA_CENTRES)) as pool:
        rows = list(pool.map(attempt, DATA_CENTRES.items()))
    return sorted(rows, key=lambda r: -r["score"])
