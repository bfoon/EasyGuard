import csv

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View

from apps.accounts.models import log_security
from apps.core.constants import ALERT_TYPES, CHANNELS, SEVERITIES, TARGET_ROLES
from apps.core.permissions import (StaffRequiredMixin, accessible_branches, accessible_orgs, can_dispatch,
                                   can_respond, is_platform_staff, require)
from apps.core.utils import as_uuid, in_gambia, p_bool, p_decimal, p_int, p_str, p_uuid, p_uuids

from . import engine
from .models import (Authority, AuthorityDispatch, EscalationPolicy, EscalationStep, Incident,
                     IncidentEvent, Notification)


def _incidents_for(user):
    return Incident.objects.filter(branch__in=accessible_branches(user)) \
        .select_related("branch", "organization", "device", "acknowledged_by")


class IncidentListView(LoginRequiredMixin, View):
    def get(self, request):
        qs = _incidents_for(request.user)
        f = {k: request.GET.get(k, "") for k in ("status", "severity", "alert_type", "org", "q", "drill")}
        if f["status"] == "active" or not any(f.values()) and "status" not in request.GET:
            qs = qs.filter(status__in=Incident.ACTIVE_STATUSES)
            f["status"] = "active"
        elif f["status"]:
            qs = qs.filter(status=f["status"])
        if f["severity"]:
            qs = qs.filter(severity=f["severity"])
        if f["alert_type"]:
            qs = qs.filter(alert_type=f["alert_type"])
        if f["org"]:
            qs = qs.filter(organization_id=as_uuid(f["org"]))
        if f["drill"] == "hide":
            qs = qs.filter(is_drill=False)
        if f["q"]:
            qs = qs.filter(Q(ref__icontains=f["q"]) | Q(title__icontains=f["q"]) | Q(branch__name__icontains=f["q"]))
        if request.GET.get("export") == "csv":
            resp = HttpResponse(content_type="text/csv")
            resp["Content-Disposition"] = f'attachment; filename="incidents-{timezone.localdate()}.csv"'
            w = csv.writer(resp)
            w.writerow(["Ref", "Opened", "Organization", "Branch", "Device", "Type", "Severity", "Status",
                        "Response (s)", "Closed", "Drill", "Resolution"])
            for i in qs[:5000]:
                w.writerow([i.ref, timezone.localtime(i.opened_at).strftime("%Y-%m-%d %H:%M:%S"), i.organization.name,
                            i.branch.name, i.device.name if i.device_id else "", i.get_alert_type_display(),
                            i.severity, i.status, i.response_seconds() or "",
                            timezone.localtime(i.closed_at).strftime("%Y-%m-%d %H:%M") if i.closed_at else "",
                            "yes" if i.is_drill else "", i.resolution_note])
            return resp
        page = Paginator(qs, 25).get_page(request.GET.get("page"))
        return render(request, "alerts/incident_list.html", {
            "page": page, "f": f, "statuses": Incident.STATUSES, "severities": SEVERITIES,
            "alert_types": ALERT_TYPES, "orgs": accessible_orgs(request.user),
        })


class IncidentDetailView(LoginRequiredMixin, View):
    def get(self, request, pk):
        incident = get_object_or_404(_incidents_for(request.user).select_related("policy", "rule"), pk=pk)
        Notification.objects.filter(user=request.user, incident=incident, is_read=False).update(is_read=True)
        chain_ok, broken_at = IncidentEvent.verify_chain(incident)
        nxt = incident.next_step()
        next_due = None
        if nxt:
            next_due = max(0, int(nxt.delay_seconds - (timezone.now() - incident.opened_at).total_seconds()))
        return render(request, "alerts/incident_detail.html", {
            "incident": incident,
            "events": incident.events.select_related("actor"),
            "dispatches": incident.dispatches.select_related("authority", "by"),
            "suggested": engine.suggested_authorities(incident),
            "can_respond": can_respond(request.user, incident),
            "can_dispatch": can_dispatch(request.user, incident),
            "chain_ok": chain_ok, "broken_at": broken_at,
            "next_step": nxt, "next_due": next_due,
            "dispatch_statuses": AuthorityDispatch.STATUSES,
            "other_open": Incident.objects.filter(branch=incident.branch, status__in=Incident.ACTIVE_STATUSES)
            .exclude(pk=incident.pk)[:5],
        })


class IncidentActionView(LoginRequiredMixin, View):
    def post(self, request, pk):
        incident = get_object_or_404(_incidents_for(request.user), pk=pk)
        action = request.POST.get("action")
        note = p_str(request.POST, "note", 2000)
        user = request.user

        if action == "note":
            require(can_respond(user, incident))
            if note:
                engine.add_note(incident, user, note)
        elif action == "acknowledge":
            require(can_respond(user, incident))
            if engine.acknowledge(incident, user, note):
                messages.success(request, "Acknowledged – escalation paused for unacknowledged steps.")
        elif action == "resolve":
            require(can_respond(user, incident))
            if incident.policy_id and incident.policy.require_resolution_note and not note:
                messages.error(request, "A resolution note is required.")
            else:
                engine.close_incident(incident, user, Incident.RESOLVED, note)
                messages.success(request, "Incident resolved.")
        elif action == "false_alarm":
            require(can_respond(user, incident))
            if not note:
                messages.error(request, "Explain why this is a false alarm.")
            else:
                outcome = engine.request_false_alarm(incident, user, note)
                messages.info(request, {
                    "closed": "Closed as false alarm.",
                    "requested": "Request recorded. A second responder must confirm (two-person rule).",
                    "waiting": "Waiting for a different person to confirm your request.",
                }[outcome])
        elif action == "reopen":
            require(can_respond(user, incident))
            engine.reopen(incident, user, note)
        elif action == "dispatch":
            require(can_dispatch(user, incident))
            authority = get_object_or_404(Authority, pk=p_uuid(request.POST, "authority"))
            channels = request.POST.getlist("channels") or None
            engine.dispatch_authority(incident, authority, channels=channels, user=user)
            messages.warning(request, f"{authority.name} alerted.")
        elif action == "call_logged":
            require(can_dispatch(user, incident))
            authority = get_object_or_404(Authority, pk=p_uuid(request.POST, "authority"))
            engine.log_manual_call(incident, authority, user, note)
            messages.success(request, f"Call to {authority.name} logged.")
        elif action == "dispatch_status":
            require(can_dispatch(user, incident))
            d = get_object_or_404(AuthorityDispatch, pk=p_uuid(request.POST, "dispatch"), incident=incident)
            status = request.POST.get("status")
            if status in dict(AuthorityDispatch.STATUSES):
                d.status = status
                d.save(update_fields=["status", "updated_at"])
                engine.log_event(incident, "dispatch", f"{d.authority.name}: {d.get_status_display()}"
                                 + (f" – {note}" if note else ""), actor=user)
                engine.broadcast_incident(incident, "updated")
        elif action == "escalate_now":
            require(can_dispatch(user, incident))
            step = incident.next_step()
            if step:
                done = list(incident.steps_done or []) + [str(step.id)]
                incident.steps_done = done
                incident.save(update_fields=["steps_done"])
                engine.log_event(incident, "escalated", f"Manually escalated by {user.get_full_name() or user}",
                                 actor=user)
                engine.execute_step(incident, step)
        elif action == "siren":
            require(can_dispatch(user, incident))
            from apps.devices.services import set_branch_sirens

            on = request.POST.get("on") == "1"
            res = set_branch_sirens(incident.branch, on, user=user, reason=f"{incident.ref}")
            engine.log_event(incident, "siren", f"Sirens {'ON' if on else 'OFF'} by {user} ({len(res)} device(s))",
                             actor=user)
            log_security(request, "device_command", f"siren {'on' if on else 'off'} {incident.branch}")
        else:
            messages.error(request, "Unknown action.")
        return redirect("alerts:incident", pk=pk)


class PanicView(LoginRequiredMixin, View):
    """Whoever presses this must always learn whether the alarm went out."""

    def get(self, request):   # signed out in between: the login page leads back here without the form
        messages.error(request, "NO alarm was raised: you had been signed out. Press PANIC again.")
        return redirect("core:dashboard")

    def post(self, request):
        mine = accessible_branches(request.user).filter(is_active=True)
        branch = mine.filter(pk=p_uuid(request.POST, "branch")).first()
        if branch is None and not request.POST.get("branch"):
            only = list(mine[:2])
            branch = only[0] if len(only) == 1 else None     # no choice made, but there is only one it can be
        if branch is None:
            if mine.exists():
                messages.error(request, "NO alarm was raised: choose the branch, then press PANIC again.")
            else:
                messages.error(request, "NO alarm was raised: there is no active branch on your account yet. "
                                        + ("Add a business and a branch first." if is_platform_staff(request.user)
                                           else "Ask your administrator for access, and call the police yourself if you are in danger."))
            return redirect("orgs:list" if is_platform_staff(request.user) and not mine.exists() else "core:dashboard")
        incident = engine.raise_panic(branch, request.user, silent=p_bool(request.POST, "silent"),
                                      note=p_str(request.POST, "note", 1000), is_drill=p_bool(request.POST, "drill"))
        messages.error(request, f"{'Silent duress' if incident.is_silent else 'Panic'} alarm raised – {incident.ref}")
        if not incident.notifications.exists():
            messages.error(request, "It reached NOBODY yet: no one is set up to be alerted for this branch. Phone for help now, "
                                    "and add people to the business afterwards.")
        return redirect("alerts:incident", pk=incident.pk)


class NotificationListView(LoginRequiredMixin, View):
    def get(self, request):
        qs = Notification.objects.filter(user=request.user).select_related("incident")
        page = Paginator(qs, 30).get_page(request.GET.get("page"))
        return render(request, "alerts/notification_list.html", {"page": page})

    def post(self, request):
        Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"ok": True})
        return redirect("alerts:notifications")


class NotificationFeedView(LoginRequiredMixin, View):
    """Polling fallback when the WebSocket is down."""

    def get(self, request):
        since = request.GET.get("since")
        qs = Notification.objects.filter(user=request.user, is_read=False).select_related(
            "incident__branch", "incident__organization", "incident__device")
        if since:
            from django.utils.dateparse import parse_datetime

            # Remove trailing timezone Z if present so parse_datetime handles it reliably
            clean_since = since.replace("Z", "+00:00") if since else since
            clean_since = clean_since.replace(" ", "+")
            try:
                dt = parse_datetime(clean_since)
                if dt:
                    if timezone.is_naive(dt):
                        dt = timezone.make_aware(dt, timezone.get_current_timezone())
                    qs = qs.filter(created_at__gt=dt)
            except Exception:
                pass
        items = [n.to_payload() for n in qs[:20]]
        return JsonResponse({"unread": Notification.objects.filter(user=request.user, is_read=False).count(),
                             "items": items, "now": timezone.now().isoformat()})


# ============================================================ authorities
class AuthorityListView(LoginRequiredMixin, View):
    def get(self, request):
        qs = Authority.objects.all() if is_platform_staff(request.user) else Authority.objects.filter(
            Q(organization__isnull=True) | Q(organization__in=accessible_orgs(request.user)), is_active=True)
        return render(request, "alerts/authority_list.html", {"authorities": qs.select_related("organization")})


class AuthorityFormView(StaffRequiredMixin, View):
    TEXT = ("name", "kind", "phone", "sms_number", "whatsapp", "email", "region", "address", "notes")

    def _ctx(self, a):
        from apps.orgs.models import Branch, Organization

        return {"a": a, "kinds": Authority.KINDS, "orgs": Organization.objects.all(), "regions": Branch.REGIONS}

    def get(self, request, pk=None):
        return render(request, "alerts/authority_form.html",
                      self._ctx(get_object_or_404(Authority, pk=pk) if pk else None))

    def post(self, request, pk=None):
        a = get_object_or_404(Authority, pk=pk) if pk else Authority()
        if request.POST.get("action") == "delete" and pk:
            a.delete()
            messages.success(request, "Authority removed.")
            return redirect("alerts:authorities")
        for f in self.TEXT:
            setattr(a, f, p_str(request.POST, f))
        a.latitude = p_decimal(request.POST, "latitude")
        a.longitude = p_decimal(request.POST, "longitude")
        a.is_national_line = p_bool(request.POST, "is_national_line")
        a.available_24_7 = p_bool(request.POST, "available_24_7")
        a.is_active = p_bool(request.POST, "is_active")
        from apps.orgs.models import Organization

        a.organization = Organization.objects.filter(pk=p_uuid(request.POST, "organization")).first()
        if not a.name or a.kind not in dict(Authority.KINDS):
            messages.error(request, "Name and type are required.")
            return render(request, "alerts/authority_form.html", self._ctx(a))
        if not in_gambia(a.latitude, a.longitude):
            messages.error(request, "Location is outside The Gambia.")
            return render(request, "alerts/authority_form.html", self._ctx(a))
        a.save()
        log_security(request, "config_change", f"authority saved: {a.name}")
        messages.success(request, f"{a.name} saved.")
        return redirect("alerts:authorities")


# ============================================================ policies
class PolicyListView(StaffRequiredMixin, View):
    def get(self, request):
        return render(request, "alerts/policy_list.html", {
            "policies": EscalationPolicy.objects.select_related("organization").prefetch_related(
                "steps__authorities"),
        })


class PolicyFormView(StaffRequiredMixin, View):
    def _ctx(self, policy):
        from apps.orgs.models import Organization

        return {"policy": policy, "steps": policy.steps.prefetch_related("authorities") if policy else [],
                "orgs": Organization.objects.all(), "channels": CHANNELS, "roles": TARGET_ROLES,
                "authorities": Authority.objects.filter(is_active=True), "alert_types": ALERT_TYPES,
                "authority_channels": [c for c in CHANNELS if c[0] != "in_app"]}

    def get(self, request, pk=None):
        return render(request, "alerts/policy_form.html",
                      self._ctx(get_object_or_404(EscalationPolicy, pk=pk) if pk else None))

    def post(self, request, pk=None):
        from apps.orgs.models import Organization

        policy = get_object_or_404(EscalationPolicy, pk=pk) if pk else EscalationPolicy()
        action = request.POST.get("action", "save")

        if action == "delete_step" and pk:
            EscalationStep.objects.filter(pk=p_uuid(request.POST, "step"), policy=policy).delete()
            messages.success(request, "Step removed.")
            return redirect("alerts:policy_edit", pk=pk)

        if action == "save_step" and pk:
            step = EscalationStep.objects.filter(pk=p_uuid(request.POST, "step"), policy=policy).first() \
                or EscalationStep(policy=policy)
            step.name = p_str(request.POST, "name", 120)
            step.order = p_int(request.POST, "order", 1, 1, 50)
            step.delay_seconds = p_int(request.POST, "delay_seconds", 0, 0, 86400)
            step.only_if_unacknowledged = p_bool(request.POST, "only_if_unacknowledged")
            step.sound_siren = p_bool(request.POST, "sound_siren")
            step.target_roles = [r for r in request.POST.getlist("target_roles") if r in dict(TARGET_ROLES)]
            step.channels = [c for c in request.POST.getlist("channels") if c in dict(CHANNELS)]
            step.authority_channels = [c for c in request.POST.getlist("authority_channels") if c in dict(CHANNELS)]
            step.save()
            step.authorities.set(Authority.objects.filter(id__in=p_uuids(request.POST, "authorities")))
            log_security(request, "config_change", f"policy step saved: {step}")
            messages.success(request, "Step saved.")
            return redirect("alerts:policy_edit", pk=pk)

        policy.name = p_str(request.POST, "name", 120)
        policy.description = p_str(request.POST, "description", 2000)
        policy.organization = Organization.objects.filter(pk=p_uuid(request.POST, "organization")).first()
        policy.require_two_person_cancel = p_bool(request.POST, "require_two_person_cancel")
        policy.require_resolution_note = p_bool(request.POST, "require_resolution_note")
        policy.is_default = p_bool(request.POST, "is_default")
        policy.alert_types = [t for t in request.POST.getlist("alert_types") if t in dict(ALERT_TYPES)]
        if not policy.name:
            messages.error(request, "Name is required.")
            return render(request, "alerts/policy_form.html", self._ctx(policy if pk else None))
        policy.save()
        if policy.is_default:
            EscalationPolicy.objects.filter(organization=policy.organization, is_default=True) \
                .exclude(pk=policy.pk).update(is_default=False)
        log_security(request, "config_change", f"policy saved: {policy}")
        messages.success(request, "Policy saved.")
        return redirect("alerts:policy_edit", pk=policy.pk)
