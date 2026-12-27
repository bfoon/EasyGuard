from django.conf import settings


def platform(request):
    ctx = {"SITE_NAME": settings.SITE_NAME, "MAP_CENTER": settings.MAP_CENTER, "MAP_ZOOM": settings.MAP_ZOOM,
           "GAMBIA_BOUNDS": settings.GAMBIA_BOUNDS, "MAP_TILES": settings.MAP_TILES}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        from apps.alerts.models import Incident, Notification
        from apps.core.permissions import accessible_branches, is_platform_staff

        staff = is_platform_staff(user)
        ctx["is_staff_operator"] = staff
        if staff:
            from apps.devices.tuya_config import connection_state

            ctx["tuya_state"] = connection_state()
        ctx["unread_count"] = Notification.objects.filter(user=user, is_read=False).count()
        branches = accessible_branches(user)
        ctx["active_incident_count"] = Incident.objects.filter(
            branch__in=branches, status__in=Incident.ACTIVE_STATUSES).count()
        ctx["panic_branches"] = branches.filter(is_active=True).order_by("organization__name", "name")[:200]
    return ctx
