import uuid
from datetime import time
from decimal import Decimal, InvalidOperation

from django.conf import settings


def p_str(post, key, max_len=255, default=""):
    return (post.get(key, default) or "").strip()[:max_len]


def as_uuid(value):
    """The id as a UUID, or None for anything that is not one (empty, cut off, tampered with).
    Filtering on None finds nothing, so callers answer "not found" instead of crashing."""
    try:
        return uuid.UUID(str(value or "").strip())
    except ValueError:
        return None


def p_uuid(post, key):
    return as_uuid(post.get(key))


def p_uuids(post, key):
    return [u for u in map(as_uuid, post.getlist(key)) if u]


def p_bool(post, key):
    return post.get(key) in ("on", "true", "1", "yes")


def p_int(post, key, default=0, minimum=None, maximum=None):
    try:
        v = int(post.get(key, default))
    except (TypeError, ValueError):
        v = default
    if minimum is not None:
        v = max(minimum, v)
    if maximum is not None:
        v = min(maximum, v)
    return v


def p_decimal(post, key):
    raw = (post.get(key) or "").strip()
    if not raw:
        return None
    try:
        return Decimal(raw).quantize(Decimal("0.000001"))
    except (InvalidOperation, ValueError):
        return None


def p_time(post, key):
    raw = (post.get(key) or "").strip()
    if not raw:
        return None
    try:
        h, m = raw.split(":")[:2]
        return time(int(h), int(m))
    except (ValueError, TypeError):
        return None


def in_gambia(lat, lng):
    if lat is None or lng is None:
        return True
    b = settings.GAMBIA_BOUNDS
    return b["min_lat"] <= float(lat) <= b["max_lat"] and b["min_lng"] <= float(lng) <= b["max_lng"]
