from django import template

from apps.core.constants import SEVERITY_COLOR

register = template.Library()


@register.filter
def sev_color(sev):
    return SEVERITY_COLOR.get(sev, "secondary")


@register.filter
def duration(seconds):
    if seconds is None:
        return "—"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m}m {s:02d}s"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h}h {m:02d}m"
    return f"{h // 24}d {h % 24}h"


@register.filter
def get_item(d, key):
    try:
        return d.get(key)
    except AttributeError:
        return None


@register.filter
def status_color(status):
    return {"open": "danger", "acknowledged": "warning", "responding": "primary", "resolved": "success",
            "false_alarm": "secondary"}.get(status, "secondary")


@register.filter
def health_color(h):
    return {"ok": "success", "offline": "danger", "low_battery": "warning", "inactive": "secondary"}.get(h, "secondary")


@register.filter
def contains(seq, item):
    try:
        return item in seq
    except TypeError:
        return False


@register.filter
def tojson(value):
    import json

    return json.dumps(value, default=str)
