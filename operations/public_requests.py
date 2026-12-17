"""Validation and idempotency for public booking submissions.

The view controls the transaction; these helpers do not write outside it.
"""
import json
import re
from uuid import UUID

from django.utils.crypto import salted_hmac

from .forms import PUBLIC_SERVICES, PublicRequestForm

PHONE_ALLOWED = re.compile(r"^[+\d\s()\-]+$")


def submission_mode(data):
    """Explicit API mode; preserve compatibility for older site clients."""
    legacy = data.get("slot_checked", False)
    if type(legacy) is not bool:
        raise ValueError("Некорректный режим бронирования.")
    mode = data.get("mode", "scheduled" if legacy else "review")
    if mode not in ("scheduled", "review"):
        raise ValueError("Выберите режим бронирования.")
    if "slot_checked" in data and legacy != (mode == "scheduled"):
        raise ValueError("Некорректный режим бронирования.")
    return mode


def submission_key(data):
    raw = data.get("submission_key")
    if "submission_key" not in data:
        return None  # legacy clients remain supported, without retry guarantees
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", raw):
        raise ValueError("Некорректный идентификатор отправки.")
    key = UUID(raw)
    if key.version != 4 or str(key) != raw.lower():
        raise ValueError("Некорректный идентификатор отправки.")
    return key


def validated_form(data):
    service = data.get("service")
    if not isinstance(service, str) or service not in PUBLIC_SERVICES:
        raise ValueError("Выберите услугу.")
    for key in ("name", "phone", "date", "time", "event", "comment"):
        value = data.get(key)
        if value is not None:
            if not isinstance(value, str):
                raise ValueError("Некорректный тип поля.")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise ValueError("Некорректный текст поля.") from None
    guests = data.get("guests") if service == "banquet" else data.get("people", data.get("guests"))
    duration = data.get("duration")
    if type(guests) not in (str, int) or type(duration) not in (str, int, type(None)):
        raise ValueError("Проверьте количество гостей и продолжительность.")
    if not re.fullmatch(r"[0-9]{1,3}", str(guests).strip()) or (
        duration not in (None, "") and not re.fullmatch(r"[0-9]{1,3}", str(duration).strip())
    ):
        raise ValueError("Проверьте количество гостей и продолжительность.")
    payload = {
        "service": service,
        "name": (data.get("name") or "").strip(),
        "phone": (data.get("phone") or "").strip(),
        "visit_date": data.get("date") or None,
        "visit_time": data.get("time") or None,
        "guests": guests,
        "duration_minutes": duration if duration is not None else "",
        "event_type": (data.get("event") or ""),
        "comment": (data.get("comment") or ""),
    }
    if not payload["name"] or not payload["phone"]:
        raise ValueError("Укажите имя и телефон.")
    if len(payload["comment"]) > 3000:
        raise ValueError("Комментарий: не более 3000 символов.")
    consent = data.get("consent")
    if not (consent is True or type(consent) is int and consent == 1
            or isinstance(consent, str) and consent in ("1", "true")):
        raise ValueError("Необходимо согласие на обработку персональных данных.")
    digits = re.sub(r"\D", "", payload["phone"])
    if not PHONE_ALLOWED.fullmatch(payload["phone"]) or not 10 <= len(digits) <= 15:
        raise ValueError("Проверьте номер телефона.")
    form = PublicRequestForm(payload)
    if not form.is_valid():
        raise ValueError("Проверьте заполнение формы.")
    return form


def submission_fingerprint(form, mode):
    # Store only a keyed digest of validated data, not a second copy of guest details.
    contents = json.dumps({"mode": mode, **form.cleaned_data}, default=str,
                          ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return salted_hmac("muller.public-submission.v1", contents, algorithm="sha256").hexdigest()
