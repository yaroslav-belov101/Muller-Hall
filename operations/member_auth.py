"""Code and password guest sessions, isolated from staff auth."""
import io
import json
import os
import re
import secrets
import time
from urllib.request import Request, urlopen

from PIL import Image, ImageOps
from django import forms
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.contrib import messages
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.http import HttpResponse
from django.middleware.csrf import rotate_token
from django.shortcuts import render, redirect
from django.utils.crypto import salted_hmac, constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_GET

from . import ratelimit
from .models import Member, GuestRequest, MemberVisit
from .db_transactions import operational_write
from .customer_key import customer_key
from django.utils import timezone
from datetime import timedelta
from .request_common import client_ip


def current(request):
    pk = request.session.get("member")
    if pk:
        members = Member.objects.defer("avatar").filter(pk=pk, generation=request.session.get("generation"))
        device = request.session.get("guest_device")
        if device:
            members = members.filter(devices__pk=device, devices__revoked=False, devices__expires__gt=timezone.now(),
                                     devices__generation=request.session.get("generation"))
        return members.first()


def register_device(request, member):
    agent = request.headers.get("User-Agent", "")
    platform = next((name for name in ("Android","iPhone","iPad","Windows","Macintosh","Linux") if name in agent),"Устройство")
    browser = next((name for name in ("Firefox","Edg","Chrome","Safari") if name in agent),"Браузер")
    session = member.devices.create(generation=member.generation, label=f"{platform} · {browser}",
                                    expires=request.session.get_expiry_date())
    request.session["guest_device"] = session.pk


def signed_in(request, member):
    register_device(request,member)
    path=request.session.pop("guest_destination", "")
    if path.startswith("/my/") and "\\" not in path:
        return redirect(path)
    return redirect("member")


def digest(text):
    return salted_hmac("muller.member", text, algorithm="sha256").hexdigest()


def deliver(identity, code):
    message = f"Код входа в Мой Müller: {code}. Действует 5 минут. Никому его не сообщайте."
    if settings.MULLER_LOCAL or (settings.DEBUG and os.getenv("MEMBER_DEV_CODES") == "1"):
        print(message, flush=True)
    elif "@" in identity and settings.EMAIL_HOST:
        if not send_mail("Мой Müller · вход", message, settings.DEFAULT_FROM_EMAIL, [identity]):
            raise ValueError
    elif "@" not in identity and os.getenv("MEMBER_SMS_URL", "").startswith("https://"):
        payload = json.dumps({"to": identity, "text": message}).encode()
        with urlopen(Request(os.environ["MEMBER_SMS_URL"], data=payload, headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + os.environ["MEMBER_SMS_TOKEN"]}), timeout=8):
            pass
    else:
        raise ValueError


@never_cache
@require_http_methods(["GET", "POST"])
def login(request):
    if current(request):
        return redirect("member")
    error = ""
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "reset":
            request.session.pop("challenge", None)
            return redirect("member_login")
        if action == "password":
            identity = request.POST.get("login", "").strip().lower()[:255]
            password = request.POST.get("password", "")
            if (ratelimit.hit("pass-ip:" + str(client_ip(request)), 600) > 25 or
                    ratelimit.hit("pass-id:" + digest(identity), 600) > 6):
                error = "Слишком много попыток. Войдите по коду или подождите 10 минут."
            else:
                member = Member.objects.only("pk", "password_hash", "generation").filter(identity=identity).first()
                if len(password) <= 128 and check_password(password, member.password_hash if member else ""):
                    request.session.pop("challenge", None)
                    request.session.pop("verified_at", None)
                    request.session.cycle_key()
                    rotate_token(request)
                    request.session.update(dict(member=member.pk, generation=member.generation))
                    return signed_in(request, member)
                error = "Проверьте контакт и пароль или войдите по коду."
        elif action == "send" and request.POST.get("consent"):
            identity = request.POST.get("identity", "").strip().lower()
            try:
                if "@" in identity:
                    validate_email(identity)
                elif not re.fullmatch(r"\+[1-9][0-9]{9,14}", identity):
                    raise ValidationError("phone")
                if len(identity) > 254:
                    raise ValidationError("length")
                if (ratelimit.hit("otp-ip:" + str(client_ip(request)), 600) > 12 or
                        ratelimit.hit("otp-id:" + digest(identity), 600) > 4):
                    error = "Слишком много запросов. Повторите через 10 минут."
                else:
                    code = f"{secrets.randbelow(1000000):06d}"
                    deliver(identity, code)
                    request.session["challenge"] = [identity, digest(identity + ":" + code), time.time(), secrets.token_hex(16)]
                    return redirect("member_login")
            except ValidationError:
                error = "Проверьте email или укажите телефон в формате +79991234567."
            except Exception:
                error = "Не удалось доставить код. Попробуйте другой канал или забронируйте без входа."
        elif action == "verify" and request.session.get("challenge"):
            identity, expected, started, nonce = request.session["challenge"]
            if time.time() - started > 300 or ratelimit.hit("otp-check:" + nonce, 310) > 5:
                request.session.pop("challenge", None)
                error = "Запросите новый код."
            elif constant_time_compare(expected, digest(identity + ":" + request.POST.get("code", ""))) and ratelimit.hit("otp-used:" + nonce, 310) == 1:
                member, _ = Member.objects.get_or_create(identity=identity, defaults={"phone": identity if "@" not in identity else ""})
                recent = request.session.pop("recent_guest_visit", None)
                if recent and request.POST.get("attach") == "yes":
                    with operational_write():
                        item = GuestRequest.objects.filter(pk=recent[0], created_at=recent[1],
                            created_at__gte=timezone.now() - timedelta(minutes=30), is_walkin=False,
                            membership__isnull=True, consent_at__isnull=False).first()
                        if item and ((item.reminder_email and item.reminder_email.lower() == identity)
                                     or ("@" not in identity and customer_key(identity) and customer_key(identity) == customer_key(item.phone))):
                            MemberVisit.objects.create(member=member, visit=item, notified=item.status + "/" + item.shift_state)
                        else:
                            from django.contrib import messages
                            messages.warning(request, "Связать заявку не удалось. Используйте исходную ссылку на статус.")
                request.session["verified_at"] = [member.pk, time.time()]
                request.session.pop("challenge")
                request.session.cycle_key()
                rotate_token(request)
                request.session.update(dict(member=member.pk, generation=member.generation))
                return signed_in(request, member)
            else:
                error = "Проверьте код."
        else:
            error = "Подтвердите согласие и запросите код."
    return render(request, "member/login.html", {"demo_codes": settings.MULLER_LOCAL or (settings.DEBUG and os.getenv("MEMBER_DEV_CODES") == "1"), "error": error, "challenge": request.session.get("challenge")})


def change_password(request, member):
    pk, stamp = request.session.get("verified_at", [None, 0])
    if pk != member.pk or time.time() - stamp > 600:
        raise ValueError("Для настройки пароля выйдите и войдите по коду. У вас будет 10 минут.")
    if request.POST.get("action") == "set_password":
        raw = request.POST.get("new_password", "")
        if not 10 <= len(raw) <= 128 or raw != request.POST.get("repeat_password"):
            raise ValueError("Введите одинаковые пароли длиной от 10 до 128 символов.")
        try:
            validate_password(raw, member)
        except ValidationError as exc:
            raise ValueError(" ".join(exc.messages)) from exc
        member.password_hash = make_password(raw)
    else:
        member.password_hash = ""
    member.generation += 1
    member.subscription = {}
    member.save(update_fields=["generation", "password_hash", "subscription"])
    request.session.pop("verified_at", None)
    request.session.cycle_key()
    rotate_token(request)
    request.session["generation"] = member.generation
    register_device(request, member)
    messages.success(request, "Настройки входа сохранены. Другие сеансы и подписка push отключены.")
    return redirect("/my/settings/")


class Profile(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs.update(autocomplete="name", placeholder="Ваше имя")
        self.fields["phone"].widget.attrs.update(type="tel", autocomplete="tel", placeholder="+7 900 000-00-00")
        self.fields["wishes"].widget.attrs["placeholder"] = "Например, у окна, подальше от колонок"
        self.fields["photo"].widget.attrs["accept"] = "image/jpeg,image/png,image/webp"
        self.fields["birthday"].widget.attrs["max"] = timezone.localdate().isoformat()
        field = self.fields["favorite_place"]
        field.queryset = field.queryset.filter(is_active=True, kind__in=["table","zone"]).exclude(online_service="")
        field.empty_label = "Без предпочтений"
        field.label_from_instance = lambda obj: obj.label

    photo = forms.FileField(label="Новая фотография до 3 МБ", required=False)
    clear_photo = forms.BooleanField(label="Удалить фотографию", required=False)

    class Meta:
        model = Member
        fields = ("name", "phone", "birthday", "favorite_place", "wishes", "reminders")
        widgets = {"birthday": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
                   "wishes": forms.Textarea(attrs={"rows": 3})}

    def clean_birthday(self):
        day = self.cleaned_data["birthday"]
        if day and day > timezone.localdate():
            raise ValidationError("Дата рождения не может быть в будущем.")
        return day

    def clean_photo(self):
        photo = self.cleaned_data["photo"]
        if not photo:
            return
        try:
            if photo.size > 3_000_000:
                raise ValueError
            with Image.open(photo, formats=["JPEG", "PNG", "WEBP"]) as img:
                if img.width * img.height > 16000000:
                    raise ValueError
                buf = io.BytesIO()
                ImageOps.fit(ImageOps.exif_transpose(img).convert("RGB"), (240, 240)).save(buf, "JPEG")
                return buf.getvalue()
        except (ValueError, OSError, Image.DecompressionBombError):
            raise ValidationError("Выберите JPEG, PNG или WebP до 3 МБ и 16 Мп.") from None


@never_cache
@require_GET
def avatar(request):
    member = current(request)
    if member and member.avatar:
        return HttpResponse(member.avatar, content_type="image/jpeg")
    return redirect("/static/photos/favicon.svg")
