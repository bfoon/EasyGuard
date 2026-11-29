import logging

from celery import shared_task

log = logging.getLogger(__name__)


@shared_task(ignore_result=True)
def escalate_incident(incident_id):
    from .engine import run_due_steps

    run_due_steps(incident_id)


@shared_task(ignore_result=True)
def sweep_escalations():
    """Safety net: re-check every active incident in case a scheduled
    escalation was lost (worker restart, broker flush)."""
    from .engine import run_due_steps
    from .models import Incident

    for pk in Incident.objects.filter(status__in=Incident.ACTIVE_STATUSES, policy__isnull=False) \
            .values_list("id", flat=True):
        try:
            run_due_steps(pk)
        except Exception:  # noqa: BLE001
            log.exception("Escalation sweep failed for %s", pk)


@shared_task(ignore_result=True, autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def send_incident_email_task(incident_id, recipients, headline):
    from .engine import render_incident_email
    from .messaging import send_email
    from .models import Incident

    incident = Incident.objects.select_related("branch", "organization", "device").get(pk=incident_id)
    subject, text, html = render_incident_email(incident, headline)
    for r in recipients:
        send_email(subject, text, html, [r])


@shared_task(ignore_result=True)
def send_sms_task(to, body):
    from .messaging import send_sms

    send_sms(to, body)


@shared_task(ignore_result=True)
def send_whatsapp_task(to, body):
    from .messaging import send_whatsapp

    send_whatsapp(to, body)


@shared_task(ignore_result=True)
def place_call_task(to, message):
    from .messaging import place_call

    place_call(to, message)


@shared_task(ignore_result=True)
def deliver_dispatch_task(dispatch_id):
    from .engine import deliver_dispatch
    from .models import AuthorityDispatch

    d = AuthorityDispatch.objects.select_related("incident__branch", "incident__organization", "authority") \
        .get(pk=dispatch_id)
    deliver_dispatch(d)
