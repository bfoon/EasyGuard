from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import SecurityEvent
from apps.orgs.models import Branch, Organization

from . import tasks, tuya_config
from .models import Device, TuyaAccount
from .tuya import TuyaCloud, TuyaError

PLAIN = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
         "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
PW = "made-up-password-1"
GOOD = "good-secret-0123456789abcdef"
EU, US = (tuya_config.DATA_CENTRES[k]["endpoint"] for k in ("eu", "us"))


def fake_tuya(home=EU, devices=("d1", "d2")):
    """Stands in for requests: accepts GOOD at one data centre only."""
    def answer(method, url, headers=None, data=None, timeout=None):
        base, path = url[:url.index("/v")], url[url.index("/v"):]
        good = TuyaCloud(headers["client_id"], GOOD, base)
        want = good._sign(method, path, "", headers.get("access_token", ""), headers["t"], headers["nonce"])
        ok = base == home and headers["sign"] == want
        if not ok:
            out = {"success": False, "code": 1004, "msg": "sign invalid"}
        elif "/token" in path:
            out = {"success": True, "result": {"access_token": "tok-" + headers["client_id"], "expire_time": 7200}}
        elif "devices/status" in path:
            out = {"success": True, "result": [{"id": d, "status": [{"code": "x", "value": 1}]}
                                               for d in devices if d in path]}
        else:
            out = {"success": True, "result": [{"id": d} for d in devices]}
        return mock.Mock(json=lambda: out, status_code=200)
    return mock.patch.multiple("requests", request=mock.Mock(side_effect=answer),
                               get=mock.Mock(side_effect=lambda u, **k: answer("GET", u, **k)))


@override_settings(STORAGES=PLAIN, TUYA_ACCESS_ID="env-access-id", TUYA_ACCESS_SECRET=GOOD, TUYA_ENDPOINT=EU)
class TuyaConnectionTests(TestCase):
    def setUp(self):
        cache.clear()
        U = get_user_model()
        self.boss = U.objects.create_superuser("boss", "b@example.com", PW)
        self.operator = U.objects.create_user("op", "o@example.com", PW)
        self.operator.profile.is_platform_staff = True
        self.operator.profile.save()
        self.client_user = U.objects.create_user("teller", "t@example.com", PW)
        self.branch = Branch.objects.create(organization=Organization.objects.create(name="Bank"), name="Westfield")
        self.client.force_login(self.boss)

    def form(self, **kw):
        return {"label": "Main", "access_id": "new-access-id", "access_secret": GOOD, "data_centre": "eu",
                "push_enabled": "on", "poll_seconds": "120", "plan_calls": "26000", "confirm_password": PW,
                "action": "connect", **kw}

    def save(self, url="/devices/tuya/new/", **kw):
        with fake_tuya():
            r = self.client.post(url, self.form(**kw))
        return r, " ".join(str(m) for m in get_messages(r.wsgi_request))

    def act(self, action, a=None, **kw):
        with fake_tuya():
            r = self.client.post("/devices/tuya/action/", {"action": action, "account": a.pk if a else "",
                                                           "confirm_password": PW, **kw})
        return " ".join(str(m) for m in get_messages(r.wsgi_request))

    def device(self, tid, **kw):
        return Device.objects.create(branch=self.branch, name=tid, tuya_device_id=tid, **kw)

    def test_env_is_used_until_an_account_is_active(self):
        self.assertEqual(TuyaCloud().access_id, "env-access-id")
        self.save()
        self.assertEqual(TuyaCloud().access_id, "new-access-id")
        self.act("use_env")
        self.assertEqual(TuyaCloud().access_id, "env-access-id")

    def test_the_secret_is_encrypted_and_never_shown(self):
        self.save()
        a = TuyaAccount.objects.get()
        self.assertNotIn(GOOD, a.secret_sealed)
        self.assertEqual(a.get_secret(), GOOD)
        for url in ("/devices/tuya/", f"/devices/tuya/{a.pk}/"):
            self.assertNotContains(self.client.get(url), GOOD)
        bad, _ = self.save(confirm_password="wrong")
        self.assertNotContains(bad, GOOD)
        self.assertFalse(SecurityEvent.objects.filter(detail__contains=GOOD).exists())

    def test_a_refused_account_does_not_replace_the_one_in_use(self):
        self.save()
        r, said = self.save(access_id="other", access_secret="typo")
        self.assertIn("still in use", said)
        self.assertContains(r, "do not belong together")
        self.assertEqual(TuyaAccount.objects.get().access_id, "new-access-id")
        a = TuyaAccount.objects.get()
        self.save(f"/devices/tuya/{a.pk}/", access_secret="typo")
        self.assertEqual(TuyaAccount.objects.get().get_secret(), GOOD)
        self.save(access_id="other", access_secret="typo", force="on")
        self.assertEqual(TuyaCloud().access_id, "other")

    def test_edit_keeps_the_secret_unless_the_id_changes(self):
        self.save()
        url = f"/devices/tuya/{TuyaAccount.objects.get().pk}/"
        self.save(url, access_secret="", poll_seconds="200")
        a = TuyaAccount.objects.get()
        self.assertEqual((a.get_secret(), a.poll_seconds, a.is_active), (GOOD, 200, True))
        _, said = self.save(url, access_secret="", access_id="another")
        self.assertIn("Enter the Access Secret", said)

    def test_switch_and_remove(self):
        self.save()
        self.save(label="Second", access_id="second-id", action="save")
        first, second = TuyaAccount.objects.get(label="Main"), TuyaAccount.objects.get(label="Second")
        self.assertFalse(second.is_active)
        self.assertIn("in use", self.act("delete", first))
        self.act("activate", second)
        self.assertEqual(TuyaCloud().access_id, "second-id")
        self.assertEqual(TuyaAccount.objects.filter(is_active=True).count(), 1)
        self.act("delete", first)
        self.assertFalse(TuyaAccount.objects.filter(pk=first.pk).exists())

    def test_each_account_has_its_own_token(self):
        self.save()
        with fake_tuya():
            one = TuyaCloud().token()
            self.save(label="Second", access_id="second-id")
            self.assertNotEqual(one, TuyaCloud().token())

    def test_move_env_into_the_app(self):
        self.act("import_env")
        a = TuyaAccount.objects.get()
        self.assertEqual((a.access_id, a.get_secret(), a.data_centre, a.is_active), ("env-access-id", GOOD, "eu", True))

    def test_who_may_do_what(self):
        self.save()
        a = TuyaAccount.objects.get()
        self.client.force_login(self.operator)
        self.assertNotContains(self.client.get("/devices/tuya/"), "Add account")
        with fake_tuya():
            self.assertTrue(self.client.post("/devices/tuya/check/").json()["ok"])
        for url in ("/devices/tuya/new/", f"/devices/tuya/{a.pk}/"):
            self.assertEqual(self.client.get(url).status_code, 403)
        for url in ("/devices/tuya/action/", "/devices/tuya/try/", "/devices/tuya/new/"):
            self.assertEqual(self.client.post(url, {"action": "use_env", "confirm_password": PW}).status_code, 403)
        self.client.force_login(self.client_user)
        for url in ("/devices/tuya/", "/devices/tuya/status/"):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get("/devices/tuya/").status_code, 302)
        self.assertTrue(TuyaAccount.objects.get().is_active)

    def test_the_password_is_asked_again_and_locks(self):
        self.save()
        a = TuyaAccount.objects.get()
        for _ in range(5):
            self.assertIn("Nothing was changed", self.act("pause", a, confirm_password="no"))
        self.assertIn("Too many", self.act("pause", a))
        self.assertFalse(TuyaAccount.objects.get().is_paused)

    def test_finds_the_data_centre(self):
        with fake_tuya(home=US):
            r = self.client.post("/devices/tuya/try/", {**self.form(), "what": "find"}).json()
        self.assertEqual((r["centres"][0]["key"], r["centres"][0]["score"]), ("us", 3))
        self.assertEqual([c["score"] for c in r["centres"][1:]], [0] * 5)
        self.assertEqual(TuyaAccount.objects.count(), 0)

    def test_warns_when_registered_devices_are_not_in_the_account(self):
        self.device("d1"), self.device("elsewhere")
        with fake_tuya():
            r = tuya_config.run_checks("id", GOOD, EU)
        self.assertTrue(r["ok"])
        self.assertIn("only 1 of 2", r["steps"][-1]["title"])

    def test_poll_uses_the_interval_of_the_account_and_reports_health(self):
        self.device("d1")
        self.save()
        with fake_tuya(), mock.patch.object(tasks, "poll_tuya_devices", wraps=tasks.poll_tuya_devices) as poll:
            tasks.tuya_poll_tick()
            tasks.tuya_poll_tick()
            self.assertEqual(poll.call_count, 1)
            self.act("use_env")
            tasks.tuya_poll_tick()
            self.assertEqual(poll.call_count, 2, "a change is polled at once")
        s = tuya_config.connection_state()
        self.assertEqual((s["level"], s["responded"], s["total"]), ("ok", 1, 1))

    def test_a_failing_account_is_shown_everywhere(self):
        self.device("d1")
        self.save(access_secret="typo", force="on")
        with fake_tuya():
            tasks.poll_tuya_devices()
        self.assertEqual(tuya_config.connection_state()["title"], "Connection failing")
        self.assertContains(self.client.get("/"), "Real devices are not being watched")
        self.client.force_login(self.client_user)
        self.assertNotContains(self.client.get("/"), "Real devices are not being watched")

    def test_paused_means_nothing_is_sent_and_no_offline_storm(self):
        old = timezone.now() - timedelta(hours=2)
        d = self.device("d1", online=True, last_seen=old)
        self.save()
        self.act("pause", TuyaAccount.objects.get())
        with self.assertRaisesMessage(TuyaError, "paused"):
            TuyaCloud().send_commands("d1", [])
        tasks.check_device_health()
        d.refresh_from_db()
        self.assertTrue(d.online)
        self.act("resume", TuyaAccount.objects.get())
        tasks.check_device_health()
        d.refresh_from_db()
        self.assertTrue(d.online, "time to answer after resuming")
        TuyaAccount.objects.update(active_since=old)
        tasks.check_device_health()
        d.refresh_from_db()
        self.assertFalse(d.online)

    def test_a_new_django_secret_key_asks_for_the_secret(self):
        self.save()
        with override_settings(SECRET_KEY="another"):
            self.assertEqual(tuya_config.connection_state()["title"], "Access Secret unreadable")
            self.assertEqual(self.client.get("/devices/tuya/").status_code, 302)  # signed out by the new key
            self.client.force_login(self.boss)
            self.assertContains(self.client.get("/devices/tuya/"), "enter the Access Secret again")
            self.assertFalse(TuyaCloud().configured)

    def test_bad_addresses(self):
        for kw in ({"endpoint": "http://x"}, {"endpoint": "https://x.example", "mq_endpoint": "ws://x"}):
            _, said = self.save(data_centre="custom", **kw)
            self.assertIn("must start with", said)

    def test_no_network_is_a_tuya_error(self):
        import requests

        with mock.patch("requests.get", side_effect=requests.ConnectionError("no route")):
            with self.assertRaises(TuyaError):
                TuyaCloud().token()
