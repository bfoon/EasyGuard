"""
The alarm engine: turns device data-points into incidents, runs escalation
ladders, notifies people and alerts authorities.
"""
import logging
import threading
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.models import Q
from django.template.loader import render_to_string
from django.utils import timezone

from .models import (Authority, AuthorityDispatch, EscalationPolicy, Incident, IncidentEvent,
                     Notification)
from .realtime import broadcast_incident, push_to_user

log = logging.getLogger(__name__)

DEDUPE_WINDOW = timedelta(minutes=30)
DEFAULT_ROLES = ["owner", "manager", "responder", "on_call"]


# ===================================================================== helpers
def log_event(incident, kind, message, actor=None, actor_label="", data=None):
    ev = IncidentEvent.objects.create(
        incident=incident, kind=kind, message=message[:2000], actor=actor,
        actor_label=actor_label or ("" if actor else "EasyGuard"), data=data or {},
    )
    Incident.objects.filter(pk=incident.pk).update(last_activity_at=timezone.now())
    return ev


def resolve_policy(org, rule=None, alert_type=None):
    """rule policy → client policy for the alert type → client default →
    platform policy for the alert type → platform default."""
    if rule and rule.policy_id:
        return rule.policy
    for scope in ({"organization": org}, {"organization__isnull": True}):
        qs = EscalationPolicy.objects.filter(**scope)
        if alert_type:
            for p in qs:
                if alert_type in (p.alert_types or []):
                    return p
        p = qs.filter(is_default=True).first()
        if p:
            return p
    return None


def site_url(path):
    return f"{settings.SITE_URL}{path}"


def short_text(incident):
    b = incident.branch
    parts = [
        f"[{incident.get_severity_display().upper()}] {incident.get_alert_type_display()}",
        f"{incident.organization.name} – {b.name}",
    ]
    if incident.device_id:
        parts.append(f"Device: {incident.device.name}{' / ' + incident.device.zone if incident.device.zone else ''}")
    if b.address:
        parts.append(f"Addr: {b.address}")
    if b.landmark:
        parts.append(f"Near: {b.landmark}")
    if incident.maps_url():
        parts.append(f"Map: {incident.maps_url()}")
    if b.contact_phone:
        parts.append(f"Site contact: {b.contact_phone}")
    parts.append(f"Ref {incident.ref}")
    if incident.is_drill:
        parts.insert(0, "*** DRILL – NOT A REAL EMERGENCY ***")
    return "\n".join(parts)


def spoken_text(incident):
    b = incident.branch
    drill = "This is a drill. " if incident.is_drill else ""
    where = f" at {b.address}" if b.address else ""
    near = f", near {b.landmark}" if b.landmark else ""
    return (f"{drill}Emergency alert from Easy Guard. {incident.get_alert_type_display()} at "
            f"{incident.organization.name}, {b.name}{where}{near}. "
            f"Severity {incident.get_severity_display()}. Reference {' '.join(incident.ref)}.")


# ===================================================================== targets
def resolve_targets(incident, roles):
    from apps.orgs.models import Membership

    User = get_user_model()
    roles = roles or DEFAULT_ROLES
    users = {}
    memberships = (Membership.objects.filter(organization=incident.organization, is_active=True,
                                             user__is_active=True)
                   .select_related("user", "user__profile").prefetch_related("branches"))
    for m in memberships:
        if not m.covers_branch(incident.branch):
            continue
        if m.role in roles or ("on_call" in roles and m.is_on_call):
            users[m.user_id] = m.user
    if "platform" in roles:
        # the same people as core.permissions.is_platform_staff: an administrator counts as the control room
        for u in User.objects.filter(Q(profile__is_platform_staff=True) | Q(is_superuser=True), is_active=True) \
                .select_related("profile"):
            users[u.id] = u
    return list(users.values())


# ===================================================================== notifications
def queue(task, *args):
    """Hand a message to the worker. When the queue (Redis) is down it is sent from here instead, in the background:
    a broken queue must neither stop the other messages of an alarm nor show an error to whoever raised it."""
    try:
        task.delay(*args)
    except Exception:  # noqa: BLE001
        log.exception("Queue is down: sending %s directly", task.name)
        threading.Thread(target=_send_now, args=(task, args), daemon=True).start()


def _send_now(task, args):
    try:
        task.run(*args)
    except Exception:  # noqa: BLE001
        log.exception("Sending %s directly failed too", task.name)
    finally:
        connection.close()


def notify_users(incident, users, channels, headline=None):
    from . import tasks

    channels = channels or ["in_app", "email"]
    headline = headline or f"{incident.get_alert_type_display()} – {incident.branch.name}"
    body = short_text(incident)
    summary = {"in_app": 0, "email": 0, "sms": 0, "whatsapp": 0, "voice": 0}
    emails = []
    for user in users:
        profile = getattr(user, "profile", None)
        if "in_app" in channels:
            n = Notification.objects.create(
                user=user, incident=incident, title=headline, body=body, severity=incident.severity,
                url=incident.to_payload()["url"], channels=channels,
            )
            push_to_user(user.id, {
                "event": "notification", "notification": n.to_payload(),
                "siren": bool(profile and profile.play_siren and incident.severity_rank >= 3 and not incident.is_silent),
            })
            summary["in_app"] += 1
        if "email" in channels and user.email and (profile is None or profile.notify_email):
            emails.append(user.email)
        if profile and profile.phone:
            if "sms" in channels and profile.notify_sms:
                queue(tasks.send_sms_task, profile.phone, f"{headline}\n{body}")
                summary["sms"] += 1
            if "voice" in channels and profile.notify_voice:
                queue(tasks.place_call_task, profile.phone, spoken_text(incident))
                summary["voice"] += 1
        if profile and "whatsapp" in channels and profile.notify_whatsapp and (profile.whatsapp or profile.phone):
            queue(tasks.send_whatsapp_task, profile.whatsapp or profile.phone, f"🚨 {headline}\n{body}")
            summary["whatsapp"] += 1
    if emails:
        queue(tasks.send_incident_email_task, str(incident.id), emails, headline)
        summary["email"] = len(emails)
    names = ", ".join(sorted({(u.get_full_name() or u.get_username()) for u in users}))[:400]
    sent = ", ".join(f"{k}:{v}" for k, v in summary.items() if v)
    log_event(incident, "notified", f"Notified {len(users)} people ({sent or 'nobody reachable'}) – {names}",
              data=summary)
    return summary


def render_incident_email(incident, headline):
    ctx = {"incident": incident, "headline": headline, "url": site_url(incident.to_payload()["url"]),
           "site_name": settings.SITE_NAME, "body": short_text(incident)}
    return (f"[{settings.SITE_NAME}] {headline} ({incident.ref})",
            render_to_string("emails/incident_alert.txt", ctx),
            render_to_string("emails/incident_alert.html", ctx))


# ===================================================================== authorities
def dispatch_authority(incident, authority, channels=None, user=None, automatic=False):
    """Alert an authority on every requested channel it supports."""
    from . import tasks

    available = authority.available_channels()
    if authority.is_national_line or len((authority.phone or "").lstrip("+")) <= 4:
        available = [c for c in available if c != "voice"]  # short codes cannot be auto-dialled
    wanted = [c for c in (channels or available) if c in available]
    created = []
    if not wanted:
        d = AuthorityDispatch.objects.create(
            incident=incident, authority=authority, channel="manual", status="manual", automatic=automatic,
            by=user, detail=f"No automated channel – call {authority.phone or 'N/A'}",
        )
        created.append(d)
        log_event(incident, "dispatch", f"ACTION REQUIRED: call {authority.name} on {authority.phone or 'N/A'} "
                                        f"and log the call on this incident.", data={"authority": str(authority.id)})
    for ch in wanted:
        d = AuthorityDispatch.objects.create(incident=incident, authority=authority, channel=ch, status="sent",
                                             automatic=automatic, by=user, detail="queued")
        queue(tasks.deliver_dispatch_task, str(d.id))
        created.append(d)
    who = "automatically" if automatic else f"by {user.get_full_name() or user.get_username()}" if user else ""
    log_event(incident, "dispatch", f"{authority.name} alerted {who} via {', '.join(wanted) or 'manual call'}",
              actor=user, data={"authority": str(authority.id), "channels": wanted})
    if incident.status in (Incident.OPEN, Incident.ACKED):
        incident.status = Incident.RESPONDING
        incident.save(update_fields=["status"])
    broadcast_incident(incident, "updated")
    return created


def deliver_dispatch(dispatch):
    from . import messaging

    inc, auth = dispatch.incident, dispatch.authority
    text = short_text(inc)
    if dispatch.channel == "sms":
        ok, detail = messaging.send_sms(auth.sms_number, f"EMERGENCY {text}")
    elif dispatch.channel == "whatsapp":
        ok, detail = messaging.send_whatsapp(auth.whatsapp, f"🚨 EMERGENCY\n{text}")
    elif dispatch.channel == "voice":
        ok, detail = messaging.place_call(auth.phone, spoken_text(inc))
    elif dispatch.channel == "email":
        subject, txt, html = render_incident_email(inc, f"EMERGENCY – {inc.get_alert_type_display()}")
        ok, detail = messaging.send_email(subject, txt, html, [auth.email])
    else:
        ok, detail = False, "unknown channel"
    dispatch.status = "sent" if ok else "failed"
    dispatch.detail = detail[:300]
    dispatch.save(update_fields=["status", "detail", "updated_at"])
    if not ok:
        log_event(inc, "dispatch", f"Delivery to {auth.name} via {dispatch.channel} failed: {detail}")
    return ok


def suggested_authorities(incident, limit=6):
    from apps.core.constants import AUTHORITY_FOR_ALERT

    kinds = AUTHORITY_FOR_ALERT.get(incident.alert_type, ["police"])
    qs = Authority.objects.filter(is_active=True).filter(
        organization__isnull=True) | Authority.objects.filter(is_active=True, organization=incident.organization)
    rows = []
    for a in qs.distinct():
        dist = a.distance_to(incident.lat, incident.lng)
        relevance = 0 if a.kind in kinds else 1
        rows.append((relevance, dist if dist is not None else 9999, a, dist))
    rows.sort(key=lambda r: (r[0], r[1]))
    return [(a, d) for _, _, a, d in rows[:limit]]


# ===================================================================== incidents
def open_incident(*, organization, branch, alert_type, severity, title, description="", device=None, rule=None,
                  policy=None, user=None, is_drill=False, is_silent=False, payload=None, sound_siren=False):
    since = timezone.now() - DEDUPE_WINDOW
    existing = Incident.objects.filter(
        branch=branch, device=device, alert_type=alert_type, status__in=Incident.ACTIVE_STATUSES,
        opened_at__gte=since, is_drill=is_drill,
    ).first()
    if existing:
        existing.trigger_count += 1
        existing.save(update_fields=["trigger_count"])
        log_event(existing, "retrigger", f"Triggered again ({existing.trigger_count}×): {description or title}",
                  data=payload or {})
        broadcast_incident(existing, "retrigger")
        return existing, False

    policy = policy or resolve_policy(organization, rule, alert_type)
    incident = Incident.objects.create(
        organization=organization, branch=branch, device=device, rule=rule, policy=policy,
        alert_type=alert_type, severity=severity, title=title[:200], description=description,
        is_drill=is_drill, is_silent=is_silent, trigger_payload=payload or {}, opened_by=user,
        latitude=device.lat if device else branch.latitude, longitude=device.lng if device else branch.longitude,
    )
    who = f" by {user.get_full_name() or user.get_username()}" if user else ""
    log_event(incident, "opened", f"Incident opened{who}: {title}", actor=user, data=payload or {})
    broadcast_incident(incident, "opened")

    if sound_siren and not is_silent and not is_drill:
        from apps.devices.services import set_branch_sirens

        res = set_branch_sirens(branch, True, user=None, reason=f"incident {incident.ref}")
        if res:
            log_event(incident, "siren", f"On-site sirens activated ({len(res)})")

    transaction.on_commit(lambda: start_escalation(incident.id))
    return incident, True


def start_escalation(incident_id):
    from . import tasks

    incident = Incident.objects.select_related("policy").get(pk=incident_id)
    if not incident.policy_id:
        users = resolve_targets(incident, DEFAULT_ROLES + ["platform"])
        notify_users(incident, users, ["in_app", "email"])
        return
    run_due_steps(incident.id)
    for step in incident.policy.steps.filter(delay_seconds__gt=0):
        try:
            tasks.escalate_incident.apply_async(args=[str(incident.id)], countdown=step.delay_seconds + 1)
        except Exception:  # noqa: BLE001 - sweep_escalations picks it up when the queue is back
            log.exception("Escalation of %s could not be scheduled", incident.ref)


def run_due_steps(incident_id):
    """Execute every escalation step that is now due. Safe to call often:
    the incident row is locked and steps are marked before running."""
    with transaction.atomic():
        # Lock only the incident row: "policy" is nullable, and PostgreSQL refuses
        # FOR UPDATE on the outer-joined side.
        incident = Incident.objects.select_for_update(of=("self",)).select_related("policy").get(pk=incident_id)
        if not incident.policy_id or not incident.is_active:
            return []
        elapsed = (timezone.now() - incident.opened_at).total_seconds()
        done = list(incident.steps_done or [])
        due, skipped = [], []
        for step in incident.policy.steps.all().order_by("delay_seconds", "order"):
            sid = str(step.id)
            if sid in done or step.delay_seconds > elapsed:
                continue
            done.append(sid)
            if step.only_if_unacknowledged and incident.status != Incident.OPEN:
                skipped.append(step)
            else:
                due.append(step)
        if not due and not skipped:
            return []
        incident.steps_done = done
        incident.save(update_fields=["steps_done"])
    for step in skipped:
        log_event(incident, "escalated", f"Step '{step.name or step.order}' skipped – incident already acknowledged")
    for step in due:
        execute_step(incident, step)
    return due


def execute_step(incident, step):
    label = step.name or f"Step {step.order}"
    if step.delay_seconds:
        log_event(incident, "escalated", f"Escalation: {label} (+{step.delay_seconds}s, no acknowledgement)")
    users = resolve_targets(incident, step.target_roles)
    if users:
        notify_users(incident, users, step.channels, headline=f"{incident.get_alert_type_display()} – "
                                                             f"{incident.branch.name}" + (" (ESCALATED)" if step.delay_seconds else ""))
    for authority in step.authorities.filter(is_active=True):
        if incident.is_drill:
            log_event(incident, "dispatch", f"Drill: would alert {authority.name} via "
                                            f"{', '.join(step.authority_channels) or 'available channels'}")
            continue
        dispatch_authority(incident, authority, channels=step.authority_channels or None, automatic=True)
    if step.sound_siren and not incident.is_silent and not incident.is_drill:
        from apps.devices.services import set_branch_sirens

        if set_branch_sirens(incident.branch, True, reason=f"escalation {incident.ref}"):
            log_event(incident, "siren", "On-site sirens activated by escalation")
    broadcast_incident(incident, "escalated")


# ===================================================================== responder actions
def _name(user):
    return user.get_full_name() or user.get_username()


def acknowledge(incident, user, note=""):
    if incident.status != Incident.OPEN:
        return False
    incident.status = Incident.ACKED
    incident.acknowledged_at = timezone.now()
    incident.acknowledged_by = user
    incident.save(update_fields=["status", "acknowledged_at", "acknowledged_by"])
    secs = incident.response_seconds()
    log_event(incident, "acknowledged", f"Acknowledged by {_name(user)} after {secs}s" + (f": {note}" if note else ""),
              actor=user, data={"response_seconds": secs})
    broadcast_incident(incident, "acknowledged")
    return True


def add_note(incident, user, note):
    log_event(incident, "note", note, actor=user)
    broadcast_incident(incident, "note")


def close_incident(incident, user, status, note=""):
    incident.status = status
    incident.closed_at = timezone.now()
    incident.closed_by = user
    incident.resolution_note = note
    if not incident.acknowledged_at:
        incident.acknowledged_at = incident.closed_at
        incident.acknowledged_by = user
    incident.save()
    kind = "resolved" if status == Incident.RESOLVED else "false_alarm"
    label = "Resolved" if status == Incident.RESOLVED else "Closed as false alarm"
    log_event(incident, kind, f"{label} by {_name(user) if user else 'system'}" + (f": {note}" if note else ""),
              actor=user)
    for d in incident.dispatches.filter(status__in=["sent", "confirmed", "on_scene"]):
        d.status = "stood_down"
        d.save(update_fields=["status", "updated_at"])
    if incident.rule_id and incident.rule.sound_siren:
        from apps.devices.services import set_branch_sirens

        set_branch_sirens(incident.branch, False, user=user, reason=f"closed {incident.ref}")
    broadcast_incident(incident, "closed")


def request_false_alarm(incident, user, note):
    """Two-person integrity rule: first request, second confirms."""
    two_person = bool(incident.policy_id and incident.policy.require_two_person_cancel)
    if not two_person:
        close_incident(incident, user, Incident.FALSE, note)
        return "closed"
    if incident.cancel_requested_by_id and incident.cancel_requested_by_id != user.id:
        close_incident(incident, user, Incident.FALSE,
                       f"{note} (confirmed – requested by {_name(incident.cancel_requested_by)})")
        return "closed"
    if incident.cancel_requested_by_id == user.id:
        return "waiting"
    incident.cancel_requested_by = user
    incident.cancel_requested_at = timezone.now()
    incident.save(update_fields=["cancel_requested_by", "cancel_requested_at"])
    log_event(incident, "cancel_request", f"{_name(user)} requested closing as false alarm: {note}. "
                                          f"A second person must confirm.", actor=user)
    broadcast_incident(incident, "cancel_request")
    return "requested"


def reopen(incident, user, note=""):
    incident.status = Incident.OPEN
    incident.closed_at = None
    incident.closed_by = None
    incident.cancel_requested_by = None
    incident.save()
    log_event(incident, "reopened", f"Reopened by {_name(user)}" + (f": {note}" if note else ""), actor=user)
    broadcast_incident(incident, "reopened")


def log_manual_call(incident, authority, user, outcome=""):
    AuthorityDispatch.objects.create(incident=incident, authority=authority, channel="manual", status="manual",
                                     by=user, detail=outcome[:300] or f"Called {authority.phone}")
    log_event(incident, "call", f"{_name(user)} called {authority.name} ({authority.phone})"
                                + (f" – {outcome}" if outcome else ""), actor=user)
    if incident.status in (Incident.OPEN, Incident.ACKED):
        incident.status = Incident.RESPONDING
        if not incident.acknowledged_at:
            incident.acknowledged_at = timezone.now()
            incident.acknowledged_by = user
        incident.save()
    broadcast_incident(incident, "updated")


def raise_panic(branch, user, silent=False, note="", is_drill=False):
    alert_type = "duress" if silent else "panic"
    title = ("Silent duress alarm" if silent else "Panic alarm") + f" raised by {_name(user)}"
    incident, _ = open_incident(
        organization=branch.organization, branch=branch, alert_type=alert_type, severity="critical",
        title=title, description=note, user=user, is_silent=silent, is_drill=is_drill,
        payload={"source": "in_app_panic"}, sound_siren=not silent,
    )
    return incident


# ===================================================================== device → incident
def evaluate_device_change(device, previous, changes, source="poll"):
    from apps.devices.models import TriggerRule

    results = []
    branch = device.branch
    rules = TriggerRule.objects.filter(device=device, is_active=True, dp_code__in=list(changes.keys()))
    for rule in rules.select_related("policy"):
        new = changes.get(rule.dp_code)
        old = previous.get(rule.dp_code)
        if rule.operator == "changed":
            hit = new != old and (old is not None or source == "sim")
        else:
            hit = rule.matches(new) and not rule.matches(old)
        if not hit or not rule.schedule_allows(branch):
            continue
        if rule.in_cooldown():
            active = device.incidents.filter(status__in=Incident.ACTIVE_STATUSES, alert_type=rule.alert_type).first()
            if active:
                log_event(active, "device", f"{device.name}: {rule.dp_code} = {new} (during cooldown)")
            continue
        rule.last_fired_at = timezone.now()
        rule.save(update_fields=["last_fired_at"])
        zone = f" – {device.zone}" if device.zone else ""
        incident, _ = open_incident(
            organization=branch.organization, branch=branch, device=device, rule=rule,
            alert_type=rule.alert_type, severity=rule.severity, title=f"{rule.name}: {device.name}{zone}",
            description=f"{rule.dp_code} changed from {old!r} to {new!r} ({source})",
            is_silent=rule.is_silent, is_drill=device.is_simulated and source == "sim",
            payload={"code": rule.dp_code, "old": old, "new": new, "source": source},
            sound_siren=rule.sound_siren,
        )
        results.append(incident)
    return results


def device_went_offline(device):
    if not device.monitor_offline:
        return None
    incident, created = open_incident(
        organization=device.branch.organization, branch=device.branch, device=device, alert_type="offline",
        severity="high" if device.category in ("alarm_hub", "panic_button") else "medium",
        title=f"Device offline: {device.name}",
        description="No report from the device. Possible power cut, network loss, or tampering.",
        is_drill=device.is_simulated,
    )
    return incident


def device_back_online(device):
    for inc in device.incidents.filter(alert_type="offline", status__in=Incident.ACTIVE_STATUSES):
        log_event(inc, "device", f"{device.name} reconnected")
        if inc.status == Incident.OPEN:
            close_incident(inc, None, Incident.RESOLVED, "Auto-resolved: device reconnected")
