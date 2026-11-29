"""Outbound channels: email, SMS, WhatsApp and voice calls (Twilio).
Each sender returns (ok: bool, detail: str)."""
import logging
from xml.sax.saxutils import escape

import requests
from django.conf import settings
from django.core.mail import EmailMultiAlternatives

log = logging.getLogger(__name__)


def twilio_configured():
    return bool(settings.TWILIO_ACCOUNT_SID and settings.TWILIO_AUTH_TOKEN and settings.TWILIO_FROM_NUMBER)


def _twilio_post(resource, data):
    url = f"https://api.twilio.com/2010-04-01/Accounts/{settings.TWILIO_ACCOUNT_SID}/{resource}.json"
    try:
        resp = requests.post(url, data=data, auth=(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN),
                             timeout=15)
        body = resp.json() if resp.content else {}
        if resp.status_code >= 300:
            return False, body.get("message", f"HTTP {resp.status_code}")
        return True, body.get("sid", "sent")
    except requests.RequestException as exc:
        return False, str(exc)


def send_sms(to, body):
    if not to:
        return False, "no number"
    if not twilio_configured():
        log.info("[SMS not configured] to=%s body=%s", to, body)
        return False, "SMS gateway not configured"
    return _twilio_post("Messages", {"To": to, "From": settings.TWILIO_FROM_NUMBER, "Body": body[:1500]})


def send_whatsapp(to, body):
    if not to:
        return False, "no number"
    if not (twilio_configured() and settings.TWILIO_WHATSAPP_FROM):
        log.info("[WhatsApp not configured] to=%s", to)
        return False, "WhatsApp gateway not configured"
    to = to if to.startswith("whatsapp:") else f"whatsapp:{to}"
    return _twilio_post("Messages", {"To": to, "From": settings.TWILIO_WHATSAPP_FROM, "Body": body[:1500]})


def place_call(to, spoken_message, repeat=3):
    """Automated voice call that reads the alarm details aloud."""
    if not to:
        return False, "no number"
    if len(to.lstrip("+")) <= 4:
        return False, f"{to} is a short code – dial it manually"
    if not twilio_configured():
        log.info("[Voice not configured] to=%s", to)
        return False, "Voice gateway not configured"
    say = escape(spoken_message)
    twiml = "<Response>" + "".join(
        f'<Say voice="alice" language="en-GB">{say}</Say><Pause length="1"/>' for _ in range(repeat)
    ) + "</Response>"
    return _twilio_post("Calls", {"To": to, "From": settings.TWILIO_FROM_NUMBER, "Twiml": twiml})


def send_email(subject, text, html, recipients):
    recipients = [r for r in recipients if r]
    if not recipients:
        return False, "no recipients"
    try:
        msg = EmailMultiAlternatives(subject, text, settings.DEFAULT_FROM_EMAIL, recipients)
        if html:
            msg.attach_alternative(html, "text/html")
        msg.send(fail_silently=False)
        return True, f"{len(recipients)} recipient(s)"
    except Exception as exc:  # noqa: BLE001
        log.error("Email failed: %s", exc)
        return False, str(exc)
