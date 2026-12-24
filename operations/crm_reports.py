"""CRM metrics over retained requests. A contact card is not a verified person."""
from datetime import timedelta

from django.db.models import Count, Exists, Max, Min, OuterRef, Q, Subquery

from .booking import business_date
from .crm_normalization import phone_query, search_name
from .customer_key import customer_key
from .models import Customer, GuestRequest

INACTIVE_DAYS = 90
OPEN = ("new", "confirmed", "in_progress")

SEGMENTS = [
    ("", "Все карточки"),
    ("regular", "Постоянные / отмеченные"),
    ("repeat", "Два и более посещения"),
    ("first", "Одно посещение"),
    ("new", "Без завершённых посещений"),
    ("inactive", "Без визита 90+ дней"),
    ("upcoming", "Открытые: сегодня и позже"),
    ("favorite", "Отмеченные сотрудником"),
    ("no_show", "Есть отметки неявки"),
    ("duplicates", "Возможные дубли"),
]
SORTS = [
    ("recent", "Последние обращения"),
    ("visits", "Больше завершённых"),
    ("last_visit", "Последние посещения"),
    ("oldest", "Давние посещения"),
]
SORT_FIELDS = {
    "recent": ("-favorite", "-last_request", "pk"),
    "visits": ("-completed", "-last_request", "pk"),
    "last_visit": ("-last_visit", "-last_request", "pk"),
    "oldest": ("last_visit", "-last_request", "pk"),
}


def profiles(today=None):
    today = today or business_date()
    latest = GuestRequest.objects.regular().filter(customer_id=OuterRef("pk")).order_by("-created_at", "-pk")
    regular = Q(visits__is_walkin=False)
    complete = regular & Q(visits__status="completed")
    upcoming = regular & Q(visits__status__in=OPEN, visits__visit_date__gte=today)
    return Customer.objects.annotate(
        guest_name=Subquery(latest.values("name")[:1]), guest_phone=Subquery(latest.values("phone")[:1]),
        total_visits=Count("visits", filter=regular),
        completed=Count("visits", filter=complete),
        first_visit=Min("visits__visit_date", filter=complete),
        last_visit=Max("visits__visit_date", filter=complete),
        last_request=Max("visits__created_at", filter=regular),
        upcoming=Count("visits", filter=upcoming),
        next_visit=Min("visits__visit_date", filter=upcoming),
        cancelled=Count("visits", filter=regular & Q(visits__status="cancelled")),
        no_show=Count("visits", filter=regular & Q(visits__status="cancelled", visits__cancellation_reason="no_show")),
        distinct_names=Count("visits__crm_name_search", distinct=True,
                             filter=regular & ~Q(visits__crm_name_search="")),
    ).filter(total_visits__gt=0)


def named_requests():
    # A full-name match only; one-word matches are too noisy. Never equate it with identity.
    return GuestRequest.objects.regular().filter(customer__isnull=False, crm_name_search__contains=" ")


def duplicate_ids():
    same_name_other = named_requests().filter(crm_name_search=OuterRef("crm_name_search")).exclude(
        customer_id=OuterRef("customer_id"))
    return named_requests().filter(Exists(same_name_other)).order_by().values("customer_id")


def possible_duplicates(customer, today=None):
    names = named_requests().filter(customer_id=customer.pk).order_by().values("crm_name_search")
    matches = named_requests().filter(crm_name_search__in=Subquery(names)).exclude(customer_id=customer.pk)
    return profiles(today).filter(pk__in=Subquery(matches.order_by().values("customer_id"))).order_by("-last_request", "pk")


def segment_conditions(today):
    return {
        "regular": Q(favorite=True) | Q(completed__gte=2),
        "repeat": Q(completed__gte=2),
        "first": Q(completed=1),
        "new": Q(completed=0),
        "inactive": Q(last_visit__lt=today - timedelta(days=INACTIVE_DAYS - 1), upcoming=0),
        "upcoming": Q(upcoming__gt=0),
        "favorite": Q(favorite=True),
        "no_show": Q(no_show__gt=0),
    }


def filter_profiles(qs, *, today, subset="", query="", sort="recent", service=""):
    if subset == "duplicates":
        qs = qs.filter(pk__in=Subquery(duplicate_ids()))
    elif subset in segment_conditions(today):
        qs = qs.filter(segment_conditions(today)[subset])
    if query:
        normalized = search_name(query)
        digits = phone_query(query)
        match = Q(crm_name_search__contains=normalized) if normalized else Q(pk__isnull=True)
        if len(digits) >= 3:
            match |= Q(crm_phone_search__contains=digits)
        found = GuestRequest.objects.regular().filter(match, customer__isnull=False).order_by().values("customer_id")
        key = customer_key(query)
        condition = Q(pk__in=Subquery(found))
        if key:
            condition |= Q(key=key)
        qs = qs.filter(condition)
    if service:
        # Membership, not a join: counts and last visits must still describe the entire card.
        related = GuestRequest.objects.regular().filter(service=service, customer_id=OuterRef("pk"))
        qs = qs.filter(Exists(related))
    if sort in ("last_visit", "oldest"):
        from django.db.models import F
        order = F("last_visit").desc(nulls_last=True) if sort == "last_visit" else F("last_visit").asc(nulls_last=True)
        return qs.order_by(order, "-last_request", "pk")
    return qs.order_by(*SORT_FIELDS.get(sort, SORT_FIELDS["recent"]))


def totals(qs, today):
    conditions = segment_conditions(today)
    # Distinct output aliases are essential: aggregating under "upcoming"/"favorite"
    # would shadow the per-card annotation / model field referenced by the filters.
    keys = ("regular", "repeat", "first", "new", "inactive", "upcoming", "favorite")
    result = qs.aggregate(card_total=Count("pk"), **{
        "segment_" + key: Count("pk", filter=conditions[key]) for key in keys
    })
    return {"total": result["card_total"], **{key: result["segment_" + key] for key in keys}}
