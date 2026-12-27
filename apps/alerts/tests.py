from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import TestCase, override_settings

from apps.orgs.models import Branch, Membership, Organization

from .models import EscalationPolicy, EscalationStep, Incident, Notification

PLAIN = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
         "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


@override_settings(STORAGES=PLAIN)
class PanicTests(TestCase):
    def setUp(self):
        cache.clear()
        U = get_user_model()
        self.boss = U.objects.create_superuser("boss", "b@example.com", "made-up-password-1")
        self.staff = U.objects.create_user("teller", "t@example.com", "made-up-password-2")
        self.org = Organization.objects.create(name="Bank")

    def branch(self, name="Westfield", **kw):
        return Branch.objects.create(organization=self.org, name=name, **kw)

    def press(self, **data):
        r = self.client.post("/alerts/panic/", data)
        self.assertEqual(r.status_code, 302)
        return " ".join(str(m) for m in get_messages(r.wsgi_request))

    def test_without_a_branch_it_says_that_no_alarm_went_out(self):
        self.client.force_login(self.boss)
        self.assertContains(self.client.get("/"), "The panic button cannot work yet")
        self.assertIn("no active branch", self.press(branch=""))
        self.assertEqual(Incident.objects.count(), 0)

    def test_nonsense_never_crashes(self):
        self.client.force_login(self.boss)
        self.branch()
        for v in ("undefined", "123", "x" * 500):
            self.assertIn("NO alarm was raised", self.press(branch=v))
        for url in ("/?org=x", "/api/map/?org=x", "/alerts/incidents/?org=x", "/alerts/?org=x"):
            self.assertLess(self.client.get(url).status_code, 500, url)

    def test_one_branch_needs_no_choice_two_do(self):
        self.client.force_login(self.boss)
        one = self.branch()
        self.press(branch="")
        self.assertEqual(Incident.objects.get().branch, one)
        self.branch("Serrekunda")
        self.assertIn("choose the branch", self.press(branch=""))
        self.assertEqual(Incident.objects.count(), 1)

    def test_only_for_branches_of_ones_own(self):
        mine, other = self.branch(), Organization.objects.create(name="Shop")
        theirs = Branch.objects.create(organization=other, name="Brikama")
        Membership.objects.create(user=self.staff, organization=self.org, role=Membership.RESPONDER)
        self.client.force_login(self.staff)
        self.assertIn("NO alarm", self.press(branch=theirs.pk))
        self.press(branch=mine.pk)
        self.assertEqual(Incident.objects.get().branch, mine)

    def test_an_administrator_is_the_control_room_and_nobody_reached_is_said(self):
        b = self.branch()
        self.client.force_login(self.boss)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post("/alerts/panic/", {"branch": b.pk})
        self.assertEqual(Notification.objects.get().user, self.boss)
        Incident.objects.all().delete()
        Membership.objects.create(user=self.staff, organization=self.org, role=Membership.VIEWER)
        get_user_model().objects.filter(pk=self.boss.pk).update(is_superuser=False)
        self.client.force_login(self.staff)
        self.assertIn("reached NOBODY", self.press(branch=b.pk))

    def test_signed_out_in_between(self):
        self.client.force_login(self.boss)
        r = self.client.get("/alerts/panic/", follow=True)
        self.assertContains(r, "NO alarm was raised")

    def test_a_broken_queue_does_not_stop_the_alarm(self):
        for u in (self.boss, self.staff):
            Membership.objects.create(user=u, organization=self.org, role=Membership.RESPONDER)
        b = self.branch()
        self.client.force_login(self.boss)
        with mock.patch("celery.app.task.Task.apply_async", side_effect=OSError("queue down")), \
                mock.patch("apps.alerts.engine.threading") as direct, \
                self.captureOnCommitCallbacks(execute=True):
            self.press(branch=b.pk)
        self.assertTrue(direct.Thread.called, "sent from here instead")
        self.assertEqual(set(Notification.objects.values_list("user", flat=True)), {self.boss.pk, self.staff.pk})

    def test_an_alarm_with_an_escalation_policy_notifies(self):
        """On PostgreSQL this failed (FOR UPDATE on the outer-joined policy) and nobody was told."""
        policy = EscalationPolicy.objects.create(name="Everyone", is_default=True)
        EscalationStep.objects.create(policy=policy, target_roles=["platform"], channels=["in_app"])
        b = self.branch()
        self.client.force_login(self.boss)
        with self.captureOnCommitCallbacks(execute=True):
            self.press(branch=b.pk)
        self.assertEqual(Incident.objects.get().policy, policy)
        self.assertEqual(Notification.objects.get().user, self.boss)
