# EasyGuard — Smart Life alarm monitoring & emergency response

EasyGuard is a Django + Bootstrap + Docker platform. It connects **Smart Life (Tuya) alarm devices**, puts every branch and sensor on a **live map of The Gambia**, and sends alerts **the moment a device triggers**: in-app siren and toast, desktop notification, email, SMS, WhatsApp and voice call. It escalates on a timer and can **alert the police, fire service, ambulance or a private guard force** based on how each of them can be reached.

Each client business monitors its own branches. Business users can acknowledge, respond, log calls and (when allowed) alert authorities. **Device and rule configuration stays with platform operators.**

---

## Quick start (Docker)

```bash
cp .env.example .env              # set DJANGO_SECRET_KEY, SMTP, Tuya, Twilio
docker compose up -d --build      # web + worker + beat + postgres + redis
docker compose exec web python manage.py seed_demo   # optional demo data
docker compose exec web python manage.py createsuperuser
```

Open http://localhost:8000. Demo users are `admin`, `operator`, `owner`, `manager`, `responder` and `viewer`, all with password `EasyGuard!2026`.

Connect Smart Life in the app: **Configure → Tuya connection**. Nothing has to be restarted.

### Local development (no Docker, no Redis)

```bash
pip install -r requirements.txt
python manage.py migrate && python manage.py seed_demo
python manage.py runserver            # Daphne serves HTTP + WebSockets
python manage.py run_monitor          # 2nd terminal: polling, health, escalations
```

Without `REDIS_URL` the app uses SQLite, an in-memory channel layer and eager Celery, so everything runs in one process.

Fire a test alarm:

```bash
python manage.py simulate_alarm --name "Front door"
python manage.py simulate_alarm --name "Kitchen smoke"
python manage.py simulate_alarm --name "Front door" --reset
```

---

## Connecting Smart Life devices

1. Create a **Cloud Development project** at https://platform.tuya.com. For The Gambia the data centre is usually **Central Europe**, which means endpoint `https://openapi.tuyaeu.com`.
2. Subscribe the project to **IoT Core** and **Authorization Token Management**. Enable **Message Service** if you want instant push.
3. Go to **Devices → Link App Account** and scan the QR code with the Smart Life account that owns the alarm.
4. In EasyGuard, open **Configure → Tuya connection → Add account** and enter the Access ID and Secret. *Find my data centre* tries all six centres; the account is tested before it replaces the present one. Accounts are entered by platform administrators (superusers); operators see the state and can run a check. Without an account in the app, the `TUYA_*` values of `.env` are used.
5. In EasyGuard, open **Import from Smart Life**, pick a branch, tick the devices and import. Each imported device gets synced (its data-point spec and status) and receives recommended trigger rules.

Devices report to EasyGuard in three ways:

| Path | Latency | Notes |
|---|---|---|
| `tuya-listener` (Pulsar push) | ~1 s | Best option. Needs Message Service enabled |
| Celery beat poll | set per account in the app (`TUYA_POLL_SECONDS` for the `.env` account) | Always on as a fallback |
| Signed webhook `POST /devices/api/ingest/` | instant | For local gateways, Home Assistant and similar |

Webhook format:

```
X-EasyGuard-Signature: hex(HMAC_SHA256(INGEST_WEBHOOK_SECRET, raw_body))
{"device_id": "<tuya id or EasyGuard uuid>", "status": {"doorcontact_state": true}, "online": true}
```

---

## How an alarm flows

```
Device data-point changes ─► Trigger rule matches (edge-triggered, cooldown, schedule: armed / after-hours)
      ─► Incident opened (de-duplicated for 30 min, location snapshotted, on-site siren optional)
      ─► Escalation policy step 0: in-app + email + SMS to on-call/responders  (instant, WebSocket)
      ─► +90 s unacknowledged: owners + control room, voice calls
      ─► +180 s unacknowledged: police alerted by SMS/voice, sirens on
```

* **Policies** are ladders of steps. Each step sets a delay, which roles to notify (on-call, responders, managers, owners, platform staff), which channels to use, and which **authorities** to alert on which channels. A policy is picked by rule, then by alert type, then by the client default, then by the platform default.
* **Authorities** (police, fire, ambulance, hospitals, private guards) record which channels they can actually be reached on. National short codes (117 / 118 / 116) can't be auto-dialled. For those the platform logs an **"ACTION REQUIRED: call 117"** step and shows a tap-to-call button. Authorities with a mobile number, email or WhatsApp are alerted automatically. Each one is ranked by **distance from the incident**.
* Responders on the incident page can **Acknowledge**, add notes, **Alert** an authority, **Log a call** (officer name, ETA), update dispatch status (confirmed / on scene), **Escalate now**, switch sirens on or off, **Resolve**, or close as a **false alarm**.

## Security features

* **Tamper-evident incident log.** Every timeline entry is SHA-256 hash-chained to the one before. The incident page verifies the chain and flags any database edit.
* **Two-person rule.** A policy can require two different people to close a life-safety alarm as false.
* **Silent duress / panic.** The in-app panic button needs a **2-second hold** to prevent accidental presses. It supports a silent mode with no siren and a drill mode in which authorities are never contacted.
* **TOTP two-factor login** (can be required for staff with `REQUIRE_2FA_FOR_STAFF=1`), login lockout after repeated failures, a security audit log (logins, device commands, config and access changes), no-store caching and strict headers.
* **Role separation.** Only platform operators configure devices, rules, policies and authorities. Owners can add responders and viewers. Dispatching authorities and arming need an owner/manager role or an explicit grant.
* **Branch-scoped access.** Members can be limited to specific branches, and WebSocket events are filtered to match.
* **Device health.** A device that goes offline opens an incident (possible power cut or tampering). Low battery and tamper data-points have their own rules, and the incident auto-resolves when the device reconnects.
* **Arm schedules.** Branches can auto-arm and auto-disarm at set times. Rules can apply *only when armed* or *only outside opening hours*.
* **Command-centre map.** Live markers flash red on alarm and the map flies to new incidents. Layers show devices, authorities and 90-day hotspots, plus a branch risk index.

## Configuration

See `.env.example`. Key settings:

| Variable | Purpose |
|---|---|
| `TUYA_ACCESS_ID`, `TUYA_ACCESS_SECRET`, `TUYA_ENDPOINT`, `TUYA_MQ_ENDPOINT` | Optional: used while no account is active under **Tuya connection** |
| `DJANGO_SECRET_KEY` | Also encrypts the Tuya secrets saved in the app. After changing it, enter them again |
| `EMAIL_*` | SMTP for alert emails |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER`, `TWILIO_WHATSAPP_FROM` | SMS, voice calls, WhatsApp |
| `SITE_URL` | Used for links in emails and SMS |
| `DEVICE_OFFLINE_AFTER_SECONDS` | Silence threshold before an offline alert (default 600) |
| `INGEST_WEBHOOK_SECRET` | HMAC key for the ingest webhook |

Without Twilio, SMS, voice and WhatsApp are logged and marked *failed / not configured*. In-app alerts and email still work. Another gateway (for example Africa's Talking) can be added in `apps/alerts/messaging.py`.

## Map tiles

The default base maps need **no API key**:

| Layer | Source |
|---|---|
| Dark grey (default) | Esri Canvas dark basemap and labels |
| Night ops | OpenStreetMap, darkened in the browser with CSS |
| Streets | OpenStreetMap |
| Satellite | Esri World Imagery and place labels |

* **Referer for map tiles.** OpenStreetMap blocks tile requests that don't say which site they come from ("Access blocked … tile usage policy"). Tile images send the site origin only (`referrerPolicy: strict-origin-when-cross-origin`). The rest of the app keeps the stricter `same-origin` policy.
* **Provider check.** A blocked or key-protected provider still returns a picture, so EasyGuard fetches one real tile over Banjul and checks the HTTP status. On 401/403 it switches to the next layer. If tiles fail outright (offline), it also switches. The Gambia border is drawn from a bundled file, so the country outline still shows when no tiles load.
* Each user's own layer choice is remembered in their browser.
* **Production.** OpenStreetMap's volunteer-run servers are not meant for a 24/7 control room. Add a free **MapTiler** key (`MAPTILER_KEY`) to get "MapTiler dark/streets" layers as the default, or set `MAP_TILE_URL` to your own tile server. Esri basemaps require attribution (shown on the map). Check Esri's terms if you resell the platform.
* CARTO basemaps are not used: they now require an API key and return "API KEY REQUIRED" tiles without one.

## Before going live

* Replace the `DEMO …` authority entries with verified station numbers and locations. The national lines 117 (police), 118 (fire) and 116 (ambulance) are seeded automatically.
* Put the app behind HTTPS (nginx, Caddy or Traefik) and set `DJANGO_DEBUG=0`, `SECURE_COOKIES=1` and your domain in `DJANGO_ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS`. Browser notifications and siren audio need HTTPS outside localhost.
* Data-point codes differ between Tuya products. After a device syncs, check its **Capabilities** panel and adjust its rules (and `arm_code` / `arm_values` for hubs).

## Project layout

```
config/            settings, ASGI (Channels), Celery + beat schedule
apps/accounts/     login, TOTP 2FA, lockout, profiles, security audit
apps/orgs/         businesses, branches (map pin, hours, arm schedule), memberships/roles
apps/devices/      Tuya client, device registry, trigger rules, commands, ingest webhook,
                   poller/health/arm-schedule tasks, tuya_listen, simulate_alarm, run_monitor
apps/alerts/       incidents, hash-chained events, escalation engine, authorities, dispatch,
                   notifications, WebSocket consumer, messaging (email/SMS/voice/WhatsApp)
apps/core/         command centre, map API, permissions, risk index, audit view
templates/, static/  Bootstrap 5 dark ops UI, Leaflet maps, live JS (siren, toasts, fallback polling)
```
