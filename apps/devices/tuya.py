"""
Minimal Tuya / Smart Life Cloud OpenAPI client.

Smart Life app devices are reachable through a Tuya IoT Cloud project:
  1. Create a Cloud Development project on https://platform.tuya.com
     (data centre: Central Europe is typical for The Gambia).
  2. Subscribe to "IoT Core" and "Authorization Token Management" APIs.
  3. Devices > Link App Account > scan the QR code with the Smart Life app.
  4. Enter Access ID and Access Secret in EasyGuard: Configure > Tuya connection.

Signing follows Tuya's "new signature" algorithm (HMAC-SHA256).
"""
import hashlib
import hmac
import json
import logging
import time
import uuid
from urllib.parse import urlencode

import requests
from django.core.cache import cache

log = logging.getLogger(__name__)

EMPTY_BODY_SHA256 = hashlib.sha256(b"").hexdigest()


class TuyaError(Exception):
    def __init__(self, message, code=None, payload=None):
        super().__init__(message)
        self.code = code
        self.payload = payload or {}


class TuyaCloud:
    """Uses the account that is active in the app, or the one given."""

    def __init__(self, access_id=None, access_secret=None, endpoint=None, timeout=10, config=None):
        self.unavailable = ""
        if not (access_id and access_secret and endpoint):
            from .tuya_config import get_config

            cfg = config or get_config()
            access_id, access_secret, endpoint = cfg.access_id, cfg.access_secret, cfg.endpoint
            self.unavailable = cfg.problem or ("The Tuya connection is paused" if cfg.paused else "")
        self.access_id = access_id
        self.access_secret = access_secret
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout
        # one token per account: after a switch the old account's token must not be used
        ident = hashlib.sha256(f"{access_id}|{access_secret}|{self.endpoint}".encode()).hexdigest()[:24]
        self.token_key = f"tuya:access_token:{ident}"

    @property
    def configured(self):
        return bool(self.access_id and self.access_secret and not self.unavailable)

    # ------------------------------------------------------------ signing
    @staticmethod
    def _path_with_query(path, params):
        if not params:
            return path
        return f"{path}?{urlencode(sorted((k, v) for k, v in params.items() if v is not None))}"

    def _sign(self, method, path_q, body_str, access_token, t, nonce):
        content_sha = hashlib.sha256(body_str.encode()).hexdigest() if body_str else EMPTY_BODY_SHA256
        string_to_sign = "\n".join([method.upper(), content_sha, "", path_q])
        message = self.access_id + (access_token or "") + t + nonce + string_to_sign
        return hmac.new(self.access_secret.encode(), message.encode(), hashlib.sha256).hexdigest().upper()

    def _headers(self, method, path_q, body_str, access_token=None):
        t = str(int(time.time() * 1000))
        nonce = uuid.uuid4().hex
        headers = {
            "client_id": self.access_id,
            "t": t,
            "nonce": nonce,
            "sign_method": "HMAC-SHA256",
            "sign": self._sign(method, path_q, body_str, access_token, t, nonce),
            "Content-Type": "application/json",
        }
        if access_token:
            headers["access_token"] = access_token
        return headers

    # ------------------------------------------------------------ token
    def _fetch_token(self):
        path_q = "/v1.0/token?grant_type=1"
        try:
            resp = requests.get(self.endpoint + path_q, headers=self._headers("GET", path_q, ""), timeout=self.timeout)
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise TuyaError(f"Could not reach Tuya ({type(exc).__name__})") from exc
        if not data.get("success"):
            raise TuyaError(f"Token request failed: {data.get('msg')}", data.get("code"), data)
        result = data["result"]
        ttl = max(int(result.get("expire_time", 7200)) - 120, 60)
        cache.set(self.token_key, result["access_token"], ttl)
        return result["access_token"]

    def token(self, force=False):
        if not self.configured:
            raise TuyaError(self.unavailable or "Tuya cloud credentials are not configured")
        tok = None if force else cache.get(self.token_key)
        return tok or self._fetch_token()

    # ------------------------------------------------------------ request
    def request(self, method, path, params=None, body=None, _retry=True):
        path_q = self._path_with_query(path, params)
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        tok = self.token()
        try:
            resp = requests.request(
                method, self.endpoint + path_q, headers=self._headers(method, path_q, body_str, tok),
                data=body_str or None, timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise TuyaError(f"Could not reach Tuya ({type(exc).__name__})") from exc
        try:
            data = resp.json()
        except ValueError as exc:
            raise TuyaError(f"Invalid response from Tuya ({resp.status_code})") from exc
        if not data.get("success"):
            # 1010 token invalid, 1011 token expired
            if _retry and str(data.get("code")) in ("1010", "1011", "1012"):
                self.token(force=True)
                return self.request(method, path, params, body, _retry=False)
            raise TuyaError(data.get("msg") or "Tuya request failed", data.get("code"), data)
        return data.get("result")

    # ------------------------------------------------------------ API helpers
    def list_devices(self, page_size=20, max_pages=25):
        """All devices in the cloud project (linked Smart Life accounts)."""
        out, last_row_key = [], None
        for _ in range(max_pages):
            params = {"page_size": page_size}
            if last_row_key:
                params["last_row_key"] = last_row_key
            result = self.request("GET", "/v2.0/cloud/thing/device", params=params) or []
            rows = result if isinstance(result, list) else result.get("list", [])
            out.extend(rows)
            if len(rows) < page_size:
                break
            last_row_key = rows[-1].get("id")
        return out

    def get_device(self, device_id):
        return self.request("GET", f"/v1.0/devices/{device_id}")

    def get_status(self, device_id):
        result = self.request("GET", f"/v1.0/devices/{device_id}/status") or []
        return {item["code"]: item.get("value") for item in result if "code" in item}

    def batch_status(self, device_ids):
        """Up to 20 ids per call. Returns {device_id: {code: value}}."""
        out = {}
        ids = list(device_ids)
        for i in range(0, len(ids), 20):
            chunk = ids[i:i + 20]
            result = self.request("GET", "/v1.0/iot-03/devices/status", params={"device_ids": ",".join(chunk)}) or []
            for row in result:
                out[row.get("id")] = {s["code"]: s.get("value") for s in row.get("status", []) if "code" in s}
        return out

    def get_specification(self, device_id):
        """Returns {'functions': [...], 'status': [...]} describing data-points."""
        return self.request("GET", f"/v1.0/devices/{device_id}/specifications") or {}

    def send_commands(self, device_id, commands):
        """commands = [{"code": "master_mode", "value": "arm"}]"""
        return self.request("POST", f"/v1.0/devices/{device_id}/commands", body={"commands": commands})
