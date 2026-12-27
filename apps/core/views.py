from datetime import timedelta

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Avg, Count, F, Q
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views import View

from apps.core.permissions import accessible_branches, accessible_orgs, is_platform_staff
from apps.core.utils import as_uuid

SEV_WEIGHT = {"critical": 10, "high": 6, "medium": 3, "low": 1, "info": 0}


def branch_risk(branch, incidents_30d, offline_devices):
    """0–100 heuristic risk score shown on the command centre."""
    score = 0.0
    for sev, is_false in incidents_30d:
        score += SEV_WEIGHT.get(sev, 0) * (0.4 if is_false else 1.0)
    score += offline_devices * 5
    if branch.is_open_now() is False and not branch.is_armed:
        score += 15
    return min(100, int(score))


class DashboardView(LoginRequiredMixin, View):
    def get(self, request):
        from apps.alerts.models import Incident
        from apps.devices.models import Device

        branches = accessible_branches(request.user).filter(is_active=True)
        org_id = as_uuid(request.GET.get("org"))
        if org_id:
            branches = branches.filter(organization_id=org_id)
        incidents = Incident.objects.filter(branch__in=branches)
        active = incidents.filter(status__in=Incident.ACTIVE_STATUSES).select_related("branch", "organization",
                                                                                         "device")
        devices = Device.objects.filter(branch__in=branches, is_active=True)
        since = timezone.now() - timedelta(days=30)
        recent = incidents.filter(opened_at__gte=since)

        avg_resp = recent.filter(acknowledged_at__isnull=False, is_drill=False).aggregate(
            v=Avg(F("acknowledged_at") - F("opened_at")))["v"]
        by_day = []
        today = timezone.localdate()
        day_counts = {}
        for i in recent.filter(opened_at__gte=timezone.now() - timedelta(days=14)).values_list("opened_at", flat=True):
            d = timezone.localtime(i).date()
            day_counts[d] = day_counts.get(d, 0) + 1
        for n in range(13, -1, -1):
            d = today - timedelta(days=n)
            by_day.append({"label": d.strftime("%d %b"), "count": day_counts.get(d, 0)})
        max_day = max([d["count"] for d in by_day] + [1])

        risk_rows = []
        inc_map = {}
        for bid, sev, st in recent.values_list("branch_id", "severity", "status"):
            inc_map.setdefault(bid, []).append((sev, st == Incident.FALSE))
        offline_map = dict(devices.filter(online=False).values("branch_id").annotate(n=Count("id"))
                           .values_list("branch_id", "n"))
        for b in branches.select_related("organization"):
            risk_rows.append((branch_risk(b, inc_map.get(b.id, []), offline_map.get(b.id, 0)), b))
        risk_rows.sort(key=lambda r: -r[0])

        by_type = recent.values("alert_type").annotate(n=Count("id")).order_by("-n")[:6]
        false_rate = 0
        closed = recent.filter(status__in=[Incident.RESOLVED, Incident.FALSE]).count()
        if closed:
            false_rate = int(100 * recent.filter(status=Incident.FALSE).count() / closed)

        return render(request, "core/dashboard.html", {
            "active": active[:50],
            "stats": {
                "active": active.count(),
                "critical": active.filter(severity="critical").count(),
                "unacked": active.filter(status=Incident.OPEN).count(),
                "devices": devices.count(),
                "online": devices.filter(online=True).count(),
                "offline": devices.filter(online=False).count(),
                "low_battery": devices.filter(battery__lte=20).count(),
                "branches": branches.count(),
                "armed": branches.exclude(arm_state="disarmed").count(),
                "avg_response": int(avg_resp.total_seconds()) if avg_resp else None,
                "month_total": recent.count(),
                "false_rate": false_rate,
            },
            "by_day": by_day, "max_day": max_day, "by_type": by_type,
            "risk_rows": risk_rows[:8],
            "orgs": accessible_orgs(request.user), "org_id": org_id,
        })


class MapDataView(LoginRequiredMixin, View):
    """GeoJSON-ish payload for the Leaflet command map."""

    def get(self, request):
        from apps.alerts.models import Authority, Incident
        from apps.devices.models import Device

        branches = accessible_branches(request.user).filter(is_active=True)
        if request.GET.get("org"):
            branches = branches.filter(organization_id=as_uuid(request.GET["org"]))
        active_by_branch = {}
        for inc in Incident.objects.filter(branch__in=branches, status__in=Incident.ACTIVE_STATUSES) \
                .select_related("branch", "organization", "device"):
            active_by_branch.setdefault(inc.branch_id, []).append(inc.to_payload())

        out_branches = []
        for b in branches.select_related("organization").annotate(
                n_dev=Count("devices", filter=Q(devices__is_active=True)),
                n_off=Count("devices", filter=Q(devices__is_active=True, devices__online=False))):
            if not b.has_location:
                continue
            out_branches.append({
                "id": str(b.id), "name": b.name, "org": b.organization.name, "lat": float(b.latitude),
                "lng": float(b.longitude), "arm_state": b.arm_state, "arm_label": b.get_arm_state_display(),
                "devices": b.n_dev, "offline": b.n_off, "incidents": active_by_branch.get(b.id, []),
                "url": f"/orgs/branches/{b.id}/", "address": b.address,
            })
        out_devices = []
        for d in Device.objects.filter(branch__in=branches, is_active=True).select_related("branch"):
            if d.latitude is None or d.longitude is None:
                continue
            out_devices.append({"id": str(d.id), "name": d.name, "lat": float(d.latitude), "lng": float(d.longitude),
                                "online": d.online, "health": d.health(), "icon": d.icon, "zone": d.zone,
                                "url": f"/devices/{d.id}/"})
        out_auth = []
        if request.GET.get("authorities") == "1":
            qs = Authority.objects.filter(is_active=True, latitude__isnull=False).filter(
                Q(organization__isnull=True) | Q(organization__in=accessible_orgs(request.user)))
            for a in qs:
                out_auth.append({"id": str(a.id), "name": a.name, "kind": a.kind, "lat": float(a.latitude),
                                 "lng": float(a.longitude), "phone": a.phone, "icon": a.icon})
        heat = []
        if request.GET.get("history") == "1":
            since = timezone.now() - timedelta(days=90)
            for lat, lng, sev in Incident.objects.filter(branch__in=branches, opened_at__gte=since,
                                                          latitude__isnull=False).values_list("latitude", "longitude",
                                                                                              "severity"):
                heat.append([float(lat), float(lng), SEV_WEIGHT.get(sev, 1)])
        return JsonResponse({"branches": out_branches, "devices": out_devices, "authorities": out_auth,
                             "history": heat})


class HealthView(View):
    def get(self, request):
        from django.db import connection

        try:
            connection.ensure_connection()
            db = True
        except Exception:  # noqa: BLE001
            db = False
        return JsonResponse({"ok": db, "db": db, "time": timezone.now().isoformat()}, status=200 if db else 503)


class AuditView(LoginRequiredMixin, View):
    def get(self, request):
        if not is_platform_staff(request.user):
            return redirect("core:dashboard")
        from apps.accounts.models import SecurityEvent

        qs = SecurityEvent.objects.select_related("user")
        kind = request.GET.get("kind")
        if kind:
            qs = qs.filter(kind=kind)
        return render(request, "core/audit.html", {"events": qs[:300], "kinds": SecurityEvent.KINDS, "kind": kind})
