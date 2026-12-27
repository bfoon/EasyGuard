import hashlib
import hmac
import json

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from apps.accounts.models import log_security
from apps.core.constants import ALERT_TYPES, SEVERITIES
from apps.core.permissions import (StaffRequiredMixin, accessible_branches, can_view_branch,
                                   is_platform_staff, require)
from apps.core.utils import in_gambia, p_bool, p_decimal, p_int, p_str, p_uuid

from .models import Device, TriggerRule
from .services import (apply_recommended_rules, ingest_status, send_command, sync_device)
from .tuya import TuyaCloud, TuyaError


def _coerce_value(raw):
    """Turn form text into the JSON type Tuya expects."""
    raw = (raw or "").strip()
    low = raw.lower()
    if low in ("true", "on"):
        return True
    if low in ("false", "off"):
        return False
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return raw


class DeviceListView(LoginRequiredMixin, View):
    def get(self, request):
        branches = accessible_branches(request.user)
        qs = Device.objects.filter(branch__in=branches).select_related("branch__organization")
        q = request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(zone__icontains=q) | Q(tuya_device_id__icontains=q)
                           | Q(branch__name__icontains=q))
        health = request.GET.get("health")
        if health == "offline":
            qs = qs.filter(online=False, is_active=True)
        elif health == "battery":
            qs = qs.filter(battery__lte=20)
        cat = request.GET.get("category")
        if cat:
            qs = qs.filter(category=cat)
        return render(request, "devices/device_list.html", {
            "devices": qs, "categories": Device.CATEGORIES, "q": q, "health": health, "category": cat,
            "tuya_configured": TuyaCloud().configured,
        })


class DeviceDetailView(LoginRequiredMixin, View):
    def get(self, request, pk):
        device = get_object_or_404(Device.objects.select_related("branch__organization"), pk=pk)
        require(can_view_branch(request.user, device.branch))
        staff = is_platform_staff(request.user)
        from apps.alerts.models import EscalationPolicy

        policies = EscalationPolicy.objects.filter(
            Q(organization__isnull=True) | Q(organization=device.branch.organization)) if staff else []
        return render(request, "devices/device_detail.html", {
            "device": device,
            "rules": device.rules.select_related("policy"),
            "events": device.events.all()[:30],
            "commands": device.commands.select_related("user")[:20] if staff else [],
            "incidents": device.incidents.all()[:10],
            "policies": policies,
            "operators": TriggerRule.OPERATORS, "schedules": TriggerRule.SCHEDULES,
            "alert_types": ALERT_TYPES, "severities": SEVERITIES,
            "status_items": sorted((device.last_status or {}).items()),
            "writable": [c for c in device.capabilities or [] if c.get("writable")],
        })


class DeviceFormView(StaffRequiredMixin, View):
    TEXT = ("name", "category", "tuya_device_id", "product_name", "model", "zone", "floor", "notes",
            "arm_code", "siren_code")

    def _ctx(self, device=None, branch_id=None):
        return {"device": device, "categories": Device.CATEGORIES,
                "branches": accessible_branches(self.request.user).filter(is_active=True),
                "branch_id": str(device.branch_id) if device and device.branch_id else branch_id}

    def get(self, request, pk=None):
        device = get_object_or_404(Device, pk=pk) if pk else None
        return render(request, "devices/device_form.html", self._ctx(device, request.GET.get("branch")))

    def post(self, request, pk=None):
        device = get_object_or_404(Device, pk=pk) if pk else Device(installed_by=request.user)
        for f in self.TEXT:
            setattr(device, f, p_str(request.POST, f, 2000 if f == "notes" else 160))
        branch = accessible_branches(request.user).filter(pk=p_uuid(request.POST, "branch")).first()
        if not branch:
            messages.error(request, "Choose a branch.")
            return render(request, "devices/device_form.html", self._ctx(device))
        device.branch = branch
        device.latitude = p_decimal(request.POST, "latitude")
        device.longitude = p_decimal(request.POST, "longitude")
        device.is_simulated = p_bool(request.POST, "is_simulated")
        device.monitor_offline = p_bool(request.POST, "monitor_offline")
        device.is_active = p_bool(request.POST, "is_active") if pk else True
        raw_arm = request.POST.get("arm_values", "").strip()
        if raw_arm:
            try:
                device.arm_values = json.loads(raw_arm)
            except ValueError:
                messages.error(request, "Arm values must be valid JSON.")
                return render(request, "devices/device_form.html", self._ctx(device))
        if not device.name:
            messages.error(request, "Device name is required.")
            return render(request, "devices/device_form.html", self._ctx(device))
        if not in_gambia(device.latitude, device.longitude):
            messages.error(request, "Device location is outside The Gambia.")
            return render(request, "devices/device_form.html", self._ctx(device))
        if device.tuya_device_id and Device.objects.filter(tuya_device_id=device.tuya_device_id) \
                .exclude(pk=device.pk).exists():
            messages.error(request, "That Tuya device is already registered.")
            return render(request, "devices/device_form.html", self._ctx(device))
        created = device._state.adding
        if device.is_simulated:
            device.online = True
        device.save()
        log_security(request, "config_change", f"device saved: {device}")
        if created and p_bool(request.POST, "apply_recommended"):
            if device.is_tuya:
                sync_device(device)
            n = apply_recommended_rules(device)
            messages.info(request, f"{n} recommended trigger rule(s) added.")
        messages.success(request, f"{device.name} saved.")
        return redirect("devices:detail", pk=device.pk)


class DeviceActionView(StaffRequiredMixin, View):
    """Configuration actions – platform staff only."""

    def post(self, request, pk):
        device = get_object_or_404(Device, pk=pk)
        action = request.POST.get("action")
        if action == "sync":
            ok, msg = sync_device(device)
            (messages.success if ok else messages.error)(request, msg)
        elif action == "command":
            code = p_str(request.POST, "code", 80)
            value = _coerce_value(request.POST.get("value"))
            ok, msg = send_command(device, code, value, user=request.user, reason=p_str(request.POST, "reason", 200))
            log_security(request, "device_command", f"{device}: {code}={value!r} ok={ok}")
            (messages.success if ok else messages.error)(request, msg)
        elif action == "recommended":
            n = apply_recommended_rules(device)
            messages.success(request, f"{n} rule(s) added.")
        elif action == "simulate":
            code = p_str(request.POST, "code", 80)
            value = _coerce_value(request.POST.get("value"))
            if not code:
                messages.error(request, "Data-point code required.")
            else:
                incidents = ingest_status(device, {code: value}, source="sim")
                log_security(request, "device_command", f"simulate {device}: {code}={value!r}")
                if incidents:
                    messages.warning(request, f"Simulation opened {len(incidents)} incident(s).")
                    return redirect("alerts:incident", pk=incidents[0].pk)
                messages.info(request, "Status recorded – no rule matched (check schedule/arm state).")
        elif action == "reset_status":
            device.last_status = {}
            device.save(update_fields=["last_status"])
            messages.info(request, "Stored status cleared.")
        elif action == "delete":
            name = device.name
            branch_id = device.branch_id
            device.delete()
            log_security(request, "config_change", f"device deleted: {name}")
            messages.success(request, f"{name} deleted.")
            return redirect("orgs:branch", pk=branch_id)
        return redirect("devices:detail", pk=device.pk)


class RuleView(StaffRequiredMixin, View):
    def post(self, request, pk):
        device = get_object_or_404(Device, pk=pk)
        action = request.POST.get("action", "save")
        if action in ("delete", "toggle"):
            rule = get_object_or_404(TriggerRule, pk=p_uuid(request.POST, "rule"), device=device)
            if action == "delete":
                rule.delete()
                messages.success(request, "Rule deleted.")
            else:
                rule.is_active = not rule.is_active
                rule.save(update_fields=["is_active"])
            return redirect("devices:detail", pk=pk)
        rule = TriggerRule.objects.filter(pk=p_uuid(request.POST, "rule"), device=device).first() \
            if request.POST.get("rule") else TriggerRule(device=device)
        rule.name = p_str(request.POST, "name", 120) or "Trigger"
        rule.dp_code = p_str(request.POST, "dp_code", 80)
        rule.operator = request.POST.get("operator", "eq")
        rule.value = p_str(request.POST, "value", 120)
        rule.alert_type = request.POST.get("alert_type", "intrusion")
        rule.severity = request.POST.get("severity", "high")
        rule.schedule = request.POST.get("schedule", "always")
        rule.cooldown_seconds = p_int(request.POST, "cooldown_seconds", 120, 0, 86400)
        rule.sound_siren = p_bool(request.POST, "sound_siren")
        rule.is_silent = p_bool(request.POST, "is_silent")
        from apps.alerts.models import EscalationPolicy

        rule.policy = EscalationPolicy.objects.filter(pk=p_uuid(request.POST, "policy")).first()
        if not rule.dp_code:
            messages.error(request, "Data-point code is required.")
            return redirect("devices:detail", pk=pk)
        rule.save()
        log_security(request, "config_change", f"rule saved: {rule}")
        messages.success(request, f"Rule '{rule.name}' saved.")
        return redirect("devices:detail", pk=pk)


class TuyaImportView(StaffRequiredMixin, View):
    def get(self, request):
        cloud = TuyaCloud()
        rows, error = [], ""
        if not cloud.configured:
            error = "Set TUYA_ACCESS_ID and TUYA_ACCESS_SECRET to import devices from Smart Life."
        else:
            try:
                rows = cloud.list_devices()
            except TuyaError as exc:
                error = f"Tuya error: {exc}"
        tuya_map = {"mal": "alarm_hub", "mcs": "door_contact", "pir": "motion_pir", "ywbj": "smoke",
                    "rqbj": "gas", "sj": "water_leak", "sos": "panic_button", "sgbj": "siren", "sp": "camera",
                    "ms": "smart_lock", "jtmspro": "smart_lock"}
        for r in rows:
            r["eg_category"] = tuya_map.get(r.get("category"), "other")
            r["display_name"] = r.get("name") or r.get("customName") or r.get("id")
            r["product"] = r.get("productName") or r.get("product_name") or ""
            r["is_online"] = bool(r.get("isOnline", r.get("online")))
        known = set(Device.objects.exclude(tuya_device_id="").values_list("tuya_device_id", flat=True))
        return render(request, "devices/tuya_import.html", {
            "rows": rows, "error": error, "known": known, "categories": Device.CATEGORIES,
            "branches": accessible_branches(request.user).filter(is_active=True),
        })

    def post(self, request):
        branch = accessible_branches(request.user).filter(pk=p_uuid(request.POST, "branch")).first()
        if not branch:
            messages.error(request, "Choose a branch to import into.")
            return redirect("devices:tuya_import")
        ids = request.POST.getlist("device_ids")
        created = 0
        for tid in ids:
            tid = tid.strip()[:64]
            if not tid or Device.objects.filter(tuya_device_id=tid).exists():
                continue
            dev = Device.objects.create(
                branch=branch, tuya_device_id=tid, installed_by=request.user,
                name=p_str(request.POST, f"name_{tid}", 160) or tid,
                category=request.POST.get(f"category_{tid}", "other"),
            )
            sync_device(dev)
            apply_recommended_rules(dev)
            created += 1
        log_security(request, "config_change", f"imported {created} Tuya devices into {branch}")
        messages.success(request, f"Imported {created} device(s) into {branch.name}.")
        return redirect("orgs:branch", pk=branch.pk)


@method_decorator(csrf_exempt, name="dispatch")
class IngestWebhookView(View):
    """POST /devices/api/ingest/  — for local gateways and bridges.

    Header  X-EasyGuard-Signature: hex(HMAC_SHA256(INGEST_WEBHOOK_SECRET, raw_body))
    Body    {"device_id": "<tuya id or EasyGuard uuid>", "status": {"doorcontact_state": true}, "online": true}
    """

    def post(self, request):
        sig = request.headers.get("X-EasyGuard-Signature", "")
        expected = hmac.new(settings.INGEST_WEBHOOK_SECRET.encode(), request.body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return HttpResponseForbidden("bad signature")
        try:
            data = json.loads(request.body)
        except ValueError:
            return JsonResponse({"ok": False, "error": "invalid json"}, status=400)
        ident = str(data.get("device_id", ""))[:64]
        device = Device.objects.filter(tuya_device_id=ident).first()
        if device is None:
            try:
                device = Device.objects.filter(pk=ident).first()
            except Exception:  # noqa: BLE001
                device = None
        if device is None:
            return JsonResponse({"ok": False, "error": "unknown device"}, status=404)
        incidents = ingest_status(device, data.get("status") or {}, source="webhook", online=data.get("online"))
        return JsonResponse({"ok": True, "incidents": [i.ref for i in incidents]})
