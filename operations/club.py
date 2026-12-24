"""One ledger calculation for staff and POS. Call mutations inside operational_write."""
import re
from django.db.models import Sum, F, Count, Q
from decimal import Decimal
from django.utils import timezone
from django.conf import settings
from .models import ClubGift, ClubBonus, ClubReceipt, ClubRules, ClubPromo, PromoUse


def club(member):
    data = ClubReceipt.objects.filter(member=member).aggregate(
        total=Sum("paid", default=0), minor=Sum("kopecks", default=0), balance=Sum(F("earned") - F("spent"), default=0),
        payments=Count("pk", filter=Q(paid__gt=0)))
    data["balance"] += PromoUse.objects.filter(member=member).aggregate(n=Sum("points", default=0))["n"]
    data["balance"] += member.bonuses.aggregate(n=Sum("points", default=0))["n"]
    total = data["total"] = data["total"] + Decimal(data["minor"]) / 100
    rules = current_rules()
    every = rules.gift_every if rules.points_enabled else 0
    return dict(data, rules=rules, rate=rules.cashback if rules.points_enabled else 0,
                left=every - data["payments"] % every if every else 0, gift=rules.gift_points)


def current_rules():
    return ClubRules.objects.filter(pk=1).first() or ClubRules()


def settle(link, amount, spent, *, actor=None, external_id=None, kopecks=0):
    if link.visit.status != "completed" or ClubReceipt.objects.filter(link=link).exists():
        raise ValueError("Нужен завершённый визит без учтённой оплаты.")
    info = club(link.member)
    if spent and not info["rules"].points_enabled:
        raise ValueError("Списание баллов отключено.")
    if type(kopecks) is not int or not 0 <= kopecks < 100:
        raise ValueError("Проверьте копейки.")
    if type(amount) is not int or type(spent) is not int or not 1 <= amount <= 10000000 or not 0 <= spent <= min(amount, info["balance"]):
        raise ValueError("Проверьте сумму и доступные баллы.")
    paid = amount - spent
    gift = info["gift"] if paid and info["left"] == 1 else 0
    receipt = ClubReceipt.objects.create(link=link, member=link.member, actor=actor, paid=paid, spent=spent,
        kopecks=kopecks, earned=(paid * 100 + kopecks) * info["rate"] // 10000 + gift, gift=gift, external_id=external_id)
    if settings.MULLER_LOCAL and paid and info["rules"].points_enabled:
        m = link.member
        day = link.visit.visit_date
        if day and m.birthday and (m.birthday.month, m.birthday.day) == (day.month, day.day):
            ClubBonus.objects.get_or_create(member=m, reason=f"День рождения · {day.year}", defaults={"points": 100})
        if m.invited_by_id and not info["payments"]:
            ClubBonus.objects.get_or_create(member=m.invited_by, reason=f"Приглашение · {receipt.pk}", defaults={"points": 50})
            ClubBonus.objects.get_or_create(member=m, reason="Первый визит по приглашению", defaults={"points": 50})
    return receipt


def normalize(raw):
    code = raw.strip().upper()
    if not re.fullmatch(r"[A-ZА-ЯЁ0-9_-]{3,36}", code):
        raise ValueError("Используйте от 3 до 36 букв, цифр, дефисов или подчёркиваний.")
    return code


def redeem(member, raw):
    promo = ClubPromo.objects.filter(code=normalize(raw), active=True, expires__gte=timezone.localdate()).first()
    if not promo or promo.uses.count() >= promo.limit:
        raise ValueError("Промокод недоступен или срок действия истёк.")
    if promo.uses.filter(member=member).exists():
        raise ValueError("Вы уже активировали этот промокод.")
    rules = current_rules()
    if not rules.promos_enabled or (promo.public and not rules.offers_enabled):
        raise ValueError("Активация приостановлена.")
    if promo.gift_title and rules.gifts_enabled:
        ClubGift.objects.create(member=member, title=promo.gift_title, expires=promo.expires)
        return PromoUse.objects.create(promo=promo, member=member, points=0)
    if not rules.points_enabled or not promo.points:
        raise ValueError("Этот промокод сейчас недоступен.")
    if not ClubReceipt.objects.filter(member=member, paid__gt=0).exists():
        raise ValueError("Промокод доступен после первой подтверждённой оплаты.")
    return PromoUse.objects.create(promo=promo, member=member, points=promo.points)
