"""Staff TOTP enrollment and verification. Secrets, passwords and recovery codes are never logged."""
import base64
import hashlib
import hmac
import re
import secrets
import struct
import time
from urllib.parse import urlsplit
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model, HASH_SESSION_KEY, logout
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import ratelimit
from .db_transactions import operational_write
from .models import ChangeLog, StaffMFA, StaffRecoveryCode

STAMP = "staff_mfa_verified"
PENDING = "staff_mfa_enrollment"
NEXT = "staff_mfa_next"
STEP = 30


class MFAUnavailable(Exception):
    pass


def cipher():
    try:
        return Fernet(settings.MFA_ENCRYPTION_KEY.encode("ascii"))
    except (ValueError, UnicodeError, AttributeError) as exc:
        raise MFAUnavailable("MFA encryption not configured") from exc


def configured():
    try:
        cipher()
        return True
    except MFAUnavailable:
        return False


def encrypt_secret(secret):
    return cipher().encrypt(secret.encode("ascii")).decode("ascii")


def decrypt_secret(encrypted):
    try:
        return cipher().decrypt(encrypted.encode("ascii")).decode("ascii")
    except (InvalidToken, ValueError, UnicodeError, AttributeError) as exc:
        raise MFAUnavailable("MFA secret unavailable") from exc


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def hotp(secret, counter, digits=6):
    """RFC 4226/6238 SHA-1 dynamic truncation; 30-second counters for TOTP."""
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 15
    number = struct.unpack(">I", digest[offset:offset+4])[0] & 0x7fffffff
    return str(number % (10 ** digits)).zfill(digits)


def match_counter(secret, code, last=-1, at=None):
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
        return None
    counter = int(time.time() if at is None else at) // STEP
    # Prefer current interval; one adjacent interval is tolerated for clock skew.
    for value in (counter, counter-1, counter+1):
        if value > last and value >= 0 and constant_time_compare(hotp(secret, value), code):
            return value
    return None


def recovery_digest(code):
    return salted_hmac("muller.staff-recovery.v1", code, algorithm="sha256").hexdigest()


def normalize_recovery(code):
    if not isinstance(code, str) or len(code) > 40:
        return ""
    normalized = code.replace("-", "").replace(" ", "").upper()
    return normalized if re.fullmatch(r"[0-9A-F]{24}", normalized) else ""


def make_recovery_codes(profile):
    profile.recovery_codes.all().delete()
    display, rows = [], []
    for _ in range(8):
        raw = secrets.token_hex(12).upper()
        display.append("-".join(raw[i:i+4] for i in range(0, len(raw), 4)))
        rows.append(StaffRecoveryCode(profile=profile, digest=recovery_digest(raw)))
    StaffRecoveryCode.objects.bulk_create(rows)
    return display


def profile_for(user):
    if not user.is_authenticated or not user.is_staff or not user.is_active:
        return None
    return StaffMFA.objects.filter(employee_id=user.pk).first()


def verified(request, profile):
    return bool(profile and request.session.get(STAMP) == [profile.employee_id, str(profile.generation)])


def mark_verified(request, profile):
    # Rotate session key after second-factor elevation, not only after password login.
    request.session.cycle_key()
    request.session[STAMP] = [profile.employee_id, str(profile.generation)]
    request.session.pop(PENDING, None)


def safe_next(raw):
    if not isinstance(raw, str) or not raw.startswith("/") or raw.startswith("//") or len(raw)>2000:
        return reverse("dashboard")
    if any(ord(c)<32 or c=="\\" for c in raw):
        return reverse("dashboard")
    try:
        parts = urlsplit(raw)
    except ValueError:
        return reverse("dashboard")
    if parts.scheme or parts.netloc or parts.fragment or not parts.path.startswith(("/staff/", "/django-admin/")):
        return reverse("dashboard")
    if parts.path in (reverse("login"), reverse("logout"), reverse("staff_mfa_challenge"), reverse("staff_security"),
                       "/django-admin/login/", "/django-admin/logout/"):
        return reverse("dashboard")
    return raw


def needs_factor(request, profile=None):
    if not request.user.is_authenticated or not request.user.is_staff or not request.user.is_active:
        return False
    profile = profile if profile is not None else profile_for(request.user)
    return bool((profile and not verified(request, profile)) or (not profile and settings.STAFF_MFA_REQUIRED))


class StaffMFAMiddleware:
    """Gate every staff and Django Admin URL after AuthenticationMiddleware; never trust a form-only check."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info.startswith(("/staff/", "/django-admin/")) and request.user.is_authenticated and request.user.is_staff and request.user.is_active:
            profile = profile_for(request.user)
            request.staff_mfa_profile = profile
            if needs_factor(request, profile):
                path = request.path_info
                allowed = {reverse("login"), reverse("logout"), "/django-admin/login/", "/django-admin/logout/"}
                allowed.add(reverse("staff_mfa_challenge") if profile else reverse("staff_security"))
                if path not in allowed:
                    if request.method not in ("GET", "HEAD"):
                        return HttpResponse("Сначала завершите проверку двухфакторного входа.", status=403)
                    request.session[NEXT] = safe_next(request.get_full_path())
                    return redirect("staff_mfa_challenge" if profile else "staff_security")
        if (request.path_info.startswith("/django-admin/") and request.method == "POST"
                and request.path_info not in ("/django-admin/login/", "/django-admin/logout/")
                and request.user.is_authenticated and request.user.is_superuser and request.user.is_staff):
            with operational_write():
                return self.get_response(request)
        return self.get_response(request)


def staff_only(request):
    if not request.user.is_staff or not request.user.is_active:
        raise PermissionDenied


def reauthenticate(request):
    password = request.POST.get("password", "")
    return bool(password and len(password)<=256 and request.user.check_password(password))


def attempted(request):
    from .request_common import client_ip
    # Rate limit across IPs for one password-authenticated account, plus all attempts from one IP.
    a = ratelimit.hit(f"mfa:account:{request.user.pk}", settings.MFA_ATTEMPT_WINDOW)
    b = ratelimit.hit(f"mfa:ip:{client_ip(request) or 'unknown'}", settings.MFA_ATTEMPT_WINDOW)
    return a <= settings.MFA_ATTEMPT_LIMIT and b <= settings.MFA_ATTEMPT_LIMIT * 3


def consume_factor(profile, code, *, allow_recovery=True):
    """Caller holds operational_write and a row lock; accepted codes cannot be reused."""
    code = str(code or "").strip()
    if re.fullmatch(r"[0-9]{6}", code):
        counter = match_counter(decrypt_secret(profile.encrypted_secret), code, profile.last_counter)
        if counter is None:
            return False, False
        profile.last_counter = counter
        profile.save(update_fields=["last_counter"])
        return True, False
    recovery = normalize_recovery(code)
    if not recovery or not allow_recovery:
        return False, False
    # Recovery also requires a usable key: losing the deployment key is an operator recovery event.
    decrypt_secret(profile.encrypted_secret)
    changed = StaffRecoveryCode.objects.filter(profile=profile, digest=recovery_digest(recovery),
                                                used_at__isnull=True).update(used_at=timezone.now())
    return changed == 1, changed == 1


def audit(user, text):
    ChangeLog.objects.create(actor=user, action=ChangeLog.Action.UPDATED, summary=text)


def render_page(request, mode, *, error="", status=200, **extra):
    if mode == "enabled" and "remaining" not in extra:
        extra["remaining"] = StaffRecoveryCode.objects.filter(profile__employee=request.user, used_at__isnull=True).count()
    response = render(request, "registration/mfa.html", {
        "mode": mode, "error": error, "required": settings.STAFF_MFA_REQUIRED,
        "configured": configured(), **extra}, status=status)
    response["Referrer-Policy"] = "strict-origin"
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def challenge(request):
    staff_only(request)
    profile = profile_for(request.user)
    if not profile:
        return redirect("staff_security" if settings.STAFF_MFA_REQUIRED else "dashboard")
    if verified(request, profile):
        return redirect(safe_next(request.session.pop(NEXT, "")))
    if request.method == "GET":
        return render_page(request, "challenge")
    if not attempted(request):
        return render_page(request, "challenge", error="Слишком много попыток. Подождите пять минут.", status=429)
    try:
        with operational_write():
            profile = StaffMFA.objects.select_for_update().filter(employee=request.user).first()
            if not profile:
                return redirect("staff_security")
            ok, recovery = consume_factor(profile, request.POST.get("code", ""))
            if not ok:
                return render_page(request, "challenge", error="Код неверен, просрочен или уже использован.", status=400)
            if recovery:
                audit(request.user, "Использован резервный код 2FA")
        mark_verified(request, profile)
        return redirect(safe_next(request.session.pop(NEXT, "")))
    except MFAUnavailable:
        return render_page(request, "challenge", error="Проверка 2FA недоступна. Обратитесь к системному администратору.", status=503)


def pending_secret(request):
    data = request.session.get(PENDING)
    if not isinstance(data, dict) or data.get("uid") != request.user.pk or not isinstance(data.get("expires"), (int, float)):
        return None
    if data["expires"] < time.time():
        request.session.pop(PENDING, None)
        return None
    try:
        return decrypt_secret(data["secret"])
    except (MFAUnavailable, KeyError):
        request.session.pop(PENDING, None)
        return None


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def security(request):
    staff_only(request)
    profile = profile_for(request.user)
    if profile and not verified(request, profile):
        return redirect("staff_mfa_challenge")
    if request.method == "GET":
        if profile:
            return render_page(request, "enabled", remaining=profile.recovery_codes.filter(used_at__isnull=True).count())
        secret = pending_secret(request)
        return render_page(request, "enroll" if secret else "start", secret=secret)
    action = request.POST.get("action")
    if action not in ("start", "confirm", "rotate", "cancel"):
        raise PermissionDenied
    if action == "cancel":
        request.session.pop(PENDING, None)
        return redirect("staff_security")
    if not configured():
        return render_page(request, "start", error="Настройка 2FA недоступна. Обратитесь к системному администратору.", status=503)
    if not attempted(request):
        secret = pending_secret(request) if not profile else None
        return render_page(request, "enabled" if profile else "enroll" if secret else "start",
                           secret=secret, error="Слишком много попыток. Подождите пять минут.", status=429)
    if action == "start" and not profile:
        if not reauthenticate(request):
            return render_page(request, "start", error="Неверный пароль.", status=400)
        secret = new_secret()
        request.session[PENDING] = {"uid": request.user.pk, "expires": time.time()+settings.MFA_ENROLL_TTL,
                                    "secret": encrypt_secret(secret)}
        return redirect("staff_security")
    if action == "confirm" and not profile:
        secret = pending_secret(request)
        if not secret:
            return render_page(request, "start", error="Настройка истекла. Начните заново.", status=409)
        counter = match_counter(secret, request.POST.get("code", "").strip())
        if counter is None:
            return render_page(request, "enroll", secret=secret, error="Код неверен. Проверьте часы устройства.", status=400)
        with operational_write():
            # Serialize two concurrent enrollment sessions; never overwrite another enabled device.
            user = get_user_model().objects.select_for_update().get(pk=request.user.pk)
            if not constant_time_compare(request.session.get(HASH_SESSION_KEY, ""), user.get_session_auth_hash()) or not user.is_active or not user.is_staff:
                logout(request)
                return redirect("login")
            if StaffMFA.objects.filter(employee=user).exists():
                request.session.pop(PENDING, None)
                return redirect("staff_mfa_challenge")
            profile = StaffMFA.objects.create(employee=user, encrypted_secret=encrypt_secret(secret), last_counter=counter)
            codes = make_recovery_codes(profile)
            audit(user, "Включена двухфакторная аутентификация")
        mark_verified(request, profile)
        return render_page(request, "codes", codes=codes)
    if action == "rotate" and profile:
        if not reauthenticate(request):
            return render_page(request, "enabled", error="Неверный пароль.", status=400)
        try:
            with operational_write():
                current = StaffMFA.objects.select_for_update().filter(pk=profile.pk).first()
                user = get_user_model().objects.select_for_update().get(pk=request.user.pk)
                if not constant_time_compare(request.session.get(HASH_SESSION_KEY, ""), user.get_session_auth_hash()) or not user.is_active or not user.is_staff:
                    logout(request)
                    return redirect("login")
                if not current or not verified(request, current):
                    return redirect("staff_mfa_challenge")
                ok, _ = consume_factor(current, request.POST.get("code", ""), allow_recovery=False)
                if not ok:
                    return render_page(request, "enabled", error="Введите свежий код приложения.", status=400)
                codes = make_recovery_codes(current)
                current.generation = uuid4()
                current.save(update_fields=["generation"])
                audit(request.user, "Обновлены резервные коды 2FA")
            mark_verified(request, current)
            return render_page(request, "codes", codes=codes)
        except MFAUnavailable:
            return render_page(request, "enabled", error="Проверка 2FA недоступна.", status=503)
    raise PermissionDenied
