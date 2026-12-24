import base64
import io
import os
import sqlite3
import tempfile
import time
from pathlib import Path
from unittest.mock import patch, MagicMock

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, SimpleTestCase, override_settings
from django.urls import reverse

from operations import mfa, ratelimit
from operations.models import StaffMFA, StaffRecoveryCode
from operations.roles import ADMIN, CHIEF, WAITER
from operations.tests import PLAIN_STATIC
from operations.db_transactions import operational_write

KEY = Fernet.generate_key().decode()
PASSWORD = "Muller-safe-password-35!"
User = get_user_model()


@override_settings(STORAGES=PLAIN_STATIC, MFA_ENCRYPTION_KEY=KEY, STAFF_MFA_REQUIRED=False, MFA_ATTEMPT_LIMIT=100)
class StaffMFATests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="admin35", password=PASSWORD, is_staff=True)
        self.user.groups.add(Group.objects.get(name=ADMIN))
        self.security = reverse("staff_security")
        self.challenge = reverse("staff_mfa_challenge")
        self.now = int(time.time()) // 30 * 30 + 10

    def begin(self, client=None):
        client = client or self.client
        client.force_login(self.user)
        res = client.post(self.security, {"action":"start", "password":PASSWORD})
        self.assertEqual(res.status_code, 302)
        page = client.get(self.security)
        return page.context["secret"]

    def enroll(self):
        seed = self.begin()
        with patch("operations.mfa.time.time", return_value=self.now):
            reply = self.client.post(self.security, {"action":"confirm", "code":mfa.hotp(seed,self.now//30)})
        self.assertEqual(reply.status_code, 200, reply.content)
        self.assertEqual(reply.context["mode"], "codes")
        return seed, reply.context["codes"]

    def login(self, client=None, next_url=None):
        c = client or self.client
        c.logout()
        data = {"username":self.user.username,"password":PASSWORD}
        if next_url:
            data["next"] = next_url
        return c.post(reverse("login"), data)

    def test_rfc_totp_vectors_and_clock_skew(self):
        key=base64.b32encode(b"12345678901234567890").decode()
        self.assertEqual(mfa.hotp(key, 1, 8), "94287082")
        self.assertEqual(mfa.hotp(key, 37037036, 8), "07081804")
        self.assertEqual(mfa.match_counter(key,mfa.hotp(key,10),last=9,at=11*30),10)
        self.assertIsNone(mfa.match_counter(key,mfa.hotp(key,10),last=10,at=11*30))
        self.assertIsNone(mfa.match_counter(key,"abcdef",at=300))

    def test_optional_existing_staff_keeps_access(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("workspace")).status_code,200)
        self.assertContains(self.client.get(self.security),"Начать настройку")

    def test_enrollment_requires_password_and_csrf(self):
        self.client.force_login(self.user)
        reply=self.client.post(self.security,{"action":"start","password":"wrong"})
        self.assertEqual(reply.status_code,400)
        self.assertNotIn(mfa.PENDING,self.client.session)
        self.assertFalse(StaffMFA.objects.exists())
        c=Client(enforce_csrf_checks=True); c.force_login(self.user)
        self.assertEqual(c.post(self.security,{"action":"start","password":PASSWORD}).status_code,403)
        self.assertEqual(self.client.post(self.security,{"action":"confirm","code":"123456"}).status_code,409)

    def test_encryption_recovery_codes_and_session_rotation(self):
        seed=self.begin()
        pending=self.client.session[mfa.PENDING]
        self.assertNotIn(seed,pending["secret"])
        session_before=self.client.session.session_key
        with patch("operations.mfa.time.time",return_value=self.now):
            reply=self.client.post(self.security,{"action":"confirm","code":mfa.hotp(seed,self.now//30)})
        profile=StaffMFA.objects.get(employee=self.user)
        self.assertNotIn(seed, profile.encrypted_secret)
        self.assertEqual(mfa.decrypt_secret(profile.encrypted_secret),seed)
        self.assertNotEqual(session_before,self.client.session.session_key)
        self.assertEqual(profile.recovery_codes.count(),8)
        code=reply.context["codes"][0]
        self.assertFalse(profile.recovery_codes.filter(digest=code).exists())
        self.assertIn("no-store",reply.headers["Cache-Control"])
        self.assertNotContains(self.client.get(self.security),code)

    def test_password_login_gates_staff_get_and_post_and_replay(self):
        secret,codes=self.enroll()
        reply=self.login(next_url=reverse("request_list"))
        self.assertRedirects(reply,self.challenge,fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("workspace")).url,self.challenge)
        self.assertEqual(self.client.post(reverse("workspace"),{"action":"open"}).status_code,403)
        with patch("operations.mfa.time.time",return_value=self.now):
            self.assertEqual(self.client.post(self.challenge,{"code":mfa.hotp(secret,self.now//30)}).status_code,400)
        with patch("operations.mfa.time.time",return_value=self.now+30):
            reply=self.client.post(self.challenge,{"code":mfa.hotp(secret,self.now//30+1)})
        self.assertEqual(reply.status_code,302)
        self.assertEqual(self.client.get(reverse("workspace")).status_code,200)
        self.login()
        with patch("operations.mfa.time.time",return_value=self.now+30):
            self.assertEqual(self.client.post(self.challenge,{"code":mfa.hotp(secret,self.now//30+1)}).status_code,400)

    def test_recovery_code_exactly_once(self):
        seed,codes=self.enroll()
        self.login()
        self.assertEqual(self.client.post(self.challenge,{"code":codes[0]}).status_code,302)
        self.assertEqual(StaffRecoveryCode.objects.filter(used_at__isnull=False).count(),1)
        self.login()
        self.assertEqual(self.client.post(self.challenge,{"code":codes[0]}).status_code,400)
        self.assertEqual(self.client.post(self.challenge,{"code":codes[1]}).status_code,302)

    def test_rotation_invalidates_other_session_and_old_codes(self):
        seed,codes=self.enroll()
        other=Client(); other.force_login(self.user)
        self.assertEqual(other.post(self.challenge,{"code":codes[0]}).status_code,302)
        with patch("operations.mfa.time.time",return_value=self.now+30):
            result=self.client.post(self.security,{"action":"rotate","password":PASSWORD,"code":mfa.hotp(seed,self.now//30+1)})
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.context["mode"],"codes")
        self.assertEqual(other.get(reverse("workspace")).url,self.challenge)
        self.assertEqual(other.post(self.challenge,{"code":codes[1]}).status_code,400)
        self.assertEqual(other.post(self.challenge,{"code":result.context["codes"][0]}).status_code,302)

    @override_settings(STAFF_MFA_REQUIRED=True)
    def test_required_enrollment_gates_django_admin_too(self):
        boss=User.objects.create_superuser(username="boss35",password=PASSWORD)
        self.client.force_login(boss)
        self.assertEqual(self.client.get("/django-admin/").url,self.security)
        self.assertEqual(self.client.post("/django-admin/auth/user/add/",{}).status_code,403)
        self.assertEqual(self.client.get(reverse("workspace")).url,self.security)
        self.assertEqual(self.client.get(self.security).status_code,200)
        self.client.post(self.security,{"action":"start","password":PASSWORD})
        secret=self.client.get(self.security).context["secret"]
        with patch("operations.mfa.time.time",return_value=self.now):
            self.assertEqual(self.client.post(self.security,{"action":"confirm","code":mfa.hotp(secret,self.now//30)}).status_code,200)
        self.assertEqual(self.client.get("/django-admin/").status_code,200)
        self.client.logout()
        self.client.post("/django-admin/login/",{"username":"boss35","password":PASSWORD,"next":"/django-admin/"})
        self.assertEqual(self.client.get("/django-admin/").url,self.challenge)

    @override_settings(MFA_ATTEMPT_LIMIT=3)
    def test_mfa_attempt_limit_is_account_scoped(self):
        self.client.force_login(self.user)
        for _ in range(3):
            self.assertEqual(self.client.post(self.security,{"action":"start","password":"wrong"}).status_code,400)
        self.assertEqual(self.client.post(self.security,{"action":"start","password":PASSWORD}).status_code,429)

    def test_wrong_encryption_key_fails_closed(self):
        seed,codes=self.enroll()
        self.login()
        with override_settings(MFA_ENCRYPTION_KEY=Fernet.generate_key().decode()):
            self.assertEqual(self.client.post(self.challenge,{"code":codes[0]}).status_code,503)
            self.assertEqual(self.client.get(reverse("workspace")).url,self.challenge)

    def test_reset_requires_explicit_confirmation_and_disables_password(self):
        self.enroll()
        with self.assertRaises(CommandError):
            call_command("reset_staff_mfa", self.user.username)
        call_command("reset_staff_mfa",self.user.username,confirm=True,stdout=io.StringIO())
        self.user.refresh_from_db()
        self.assertFalse(self.user.has_usable_password())
        self.assertFalse(StaffMFA.objects.exists())
        self.assertEqual(self.client.get(reverse("workspace")).status_code,302)
        self.assertNotEqual(self.login().status_code,302)

    def test_safe_next_rejects_external_and_auth_loops(self):
        for bad in ("https://attacker.example", "//attacker.example", "/staff/login/", "/staff/security/challenge/", "/staff/\\evil", "/"):
            self.assertEqual(mfa.safe_next(bad),reverse("dashboard"))
        self.assertEqual(mfa.safe_next("/django-admin/auth/user/"),"/django-admin/auth/user/")


@override_settings(STORAGES=PLAIN_STATIC, MFA_ENCRYPTION_KEY="", STAFF_MFA_REQUIRED=False)
class RuntimeTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_health_readiness_and_header_without_private_details(self):
        self.assertEqual(self.client.get(reverse("health_live")).json(),{"status":"ok"})
        reply=self.client.get(reverse("health_ready"))
        self.assertEqual(reply.json(),{"status":"ready"})
        self.assertRegex(reply.headers["X-Request-ID"],r"^[0-9a-f]{32}$")
        with override_settings(HEALTH_CHECK_TOKEN="test-token"):
            self.assertEqual(self.client.get(reverse("health_ready")).status_code,404)
            self.assertEqual(self.client.get(reverse("health_ready"),HTTP_AUTHORIZATION="Bearer test-token").status_code,200)

    def test_dependency_failure_returns_sanitized_503(self):
        with patch("operations.health.cache.set",side_effect=RuntimeError("secret-path")):
            with self.assertLogs("muller.runtime",level="ERROR") as capture:
                reply=self.client.get(reverse("health_ready"))
            self.assertEqual(reply.status_code,503)
            self.assertEqual(reply.json(),{"status":"unavailable"})
            self.assertNotIn("secret-path"," ".join(capture.output))
            self.assertIn("route=health_ready"," ".join(capture.output))

    def test_system_panel_only_chief(self):
        for role in (CHIEF, ADMIN, WAITER):
            user=User.objects.create_user(username=role,is_staff=True)
            user.groups.add(Group.objects.get(name=role))
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("system_status")).status_code,200 if role==CHIEF else 403)

    def test_redis_failure_fails_closed(self):
        with override_settings(RATELIMIT_REDIS_URL="redis://unavailable"):
            with patch("operations.ratelimit.redis_client",side_effect=RuntimeError("PRIVATE_REDIS_PASSWORD")):
                with self.assertLogs("muller.runtime",level="ERROR") as capture:
                    response=self.client.get(reverse("public_availability"))
                self.assertEqual(response.status_code,503)
                self.assertNotContains(response,"PRIVATE_REDIS_PASSWORD",status_code=503)
                self.assertNotIn("PRIVATE_REDIS_PASSWORD"," ".join(capture.output))

    def test_backup_permissions_and_freshness(self):
        with tempfile.TemporaryDirectory() as folder:
            source=Path(folder)/"source.sqlite3"
            with sqlite3.connect(source) as db:
                db.execute("create table django_migrations (id integer primary key)")
                db.execute("insert into django_migrations values (1)")
            out=Path(folder)/"copies"
            call_command("backup_db",source=str(source),dir=str(out),stdout=io.StringIO())
            backup=next(out.glob("*.sqlite3.gz"))
            if os.name!="nt":
                self.assertEqual(backup.stat().st_mode & 0o777,0o600)
            call_command("verify_backup",str(backup),stdout=io.StringIO())
            from django.db import connection
            if connection.vendor=="sqlite":
                call_command("verify_latest_backup",dir=str(out),stdout=io.StringIO())
                os.utime(backup,(1,1))
                with self.assertRaises(CommandError):
                    call_command("verify_latest_backup",dir=str(out),max_age_hours=1,stdout=io.StringIO())

    def test_monitoring_logs_only_route_name_no_token(self):
        from config.monitoring import RuntimeMonitoringMiddleware
        from django.test import RequestFactory
        from django.http import HttpResponse
        from types import SimpleNamespace
        request=RequestFactory().get("/booking/status/SECRET_TOKEN/?email=private@example.com")
        request.resolver_match=SimpleNamespace(url_name="public_request_status")
        middleware=RuntimeMonitoringMiddleware(lambda request:HttpResponse(status=500))
        with self.assertLogs("muller.runtime",level="ERROR") as capture:
            reply=middleware(request)
        line=" ".join(capture.output)
        self.assertIn("route=public_request_status",line)
        self.assertNotIn("SECRET_TOKEN",line)
        self.assertNotIn("private@example.com",line)
        self.assertIn(reply.headers["X-Request-ID"],line)


class InfrastructureUnitTests(SimpleTestCase):
    @override_settings(RATELIMIT_REDIS_URL="redis://example",RATELIMIT_PREFIX="test")
    def test_redis_uses_atomic_script_and_hashed_key(self):
        connection=MagicMock()
        connection.eval.return_value=3
        connection.get.return_value=b"3"
        with patch("operations.ratelimit.redis_client",return_value=connection):
            self.assertEqual(ratelimit.hit("private-user",120),3)
            args=connection.eval.call_args.args
            self.assertIn("PEXPIRE",args[0])
            self.assertEqual(args[1],1)
            self.assertNotIn("private-user",args[2])
            self.assertEqual(args[3],120000)
            self.assertEqual(ratelimit.count("private-user",120),3)
            ratelimit.reset("private-user")
            connection.delete.assert_called_once_with(args[2])

    def test_postgres_gate_acquired_inside_transaction(self):
        connection=MagicMock(); connection.vendor="postgresql"
        cursor=connection.cursor.return_value.__enter__.return_value
        with patch("operations.db_transactions.connections",{"default":connection}),patch("operations.db_transactions.transaction.atomic") as atomic:
            scope=atomic.return_value
            with operational_write():
                scope.__enter__.assert_called_once()
                cursor.execute.assert_called_once_with("SELECT pg_advisory_xact_lock(%s, %s)",[1297435724,35])
            scope.__exit__.assert_called_once()
