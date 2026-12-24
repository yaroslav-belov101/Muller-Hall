"""Read-only RK7 GetOrder. Never send payments or credentials to a browser."""
import base64
import os
import re
import ssl
import uuid
from http.client import HTTPSConnection, HTTPException
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .club import settle
from .db_transactions import operational_write
from .models import KeeperMatch, MemberVisit
from .service_orders import is_manager

MAX_RESPONSE = 2_000_000


def mode():
    if settings.MULLER_LOCAL:
        return "demo"
    if all(os.getenv(k) for k in ("RK7_URL", "RK7_USER", "RK7_PASSWORD")):
        return "live"
    return "off"


def fetch(guid):
    if mode() != "live":
        raise ValueError("Связь с r_keeper не настроена.")
    url = urlsplit(os.environ["RK7_URL"])
    if (url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment
            or url.path != "/rk7api/v0/xmlinterface.xml"):
        raise ValueError("Проверьте адрес XML-интерфейса.")
    auth = base64.b64encode((os.environ["RK7_USER"] + ":" + os.environ["RK7_PASSWORD"]).encode()).decode()
    root = ET.Element("RK7Query")
    cmd = ET.SubElement(root, "RK7CMD", CMD="GetOrder")
    ET.SubElement(cmd, "Order", guid="{" + str(guid).upper() + "}")
    context = ssl.create_default_context(cafile=os.getenv("RK7_CA_FILE") or None)
    conn = HTTPSConnection(url.hostname, url.port or 443, timeout=6, context=context)
    try:
        conn.request("POST", url.path, body=ET.tostring(root, encoding="utf-8"),
                     headers={"Authorization": "Basic " + auth, "Content-Type": "text/xml; charset=utf-8"})
        res = conn.getresponse()
        if res.status != 200:
            raise ValueError("Проверьте права XML-интерфейса и адрес сервера.")
        return res.read(MAX_RESPONSE + 1)
    finally:
        conn.close()


def parse_order(payload, guid):
    if len(payload) > MAX_RESPONSE or b"<!DOCTYPE" in payload.upper() or b"\0" in payload:
        raise ValueError("Недопустимый формат ответа.")
    root = ET.fromstring(payload)
    if root.tag != "RK7QueryResult" or root.get("Status") != "Ok":
        raise ValueError("Касса не подтвердила запрос.")
    results = root.findall("CommandResult")
    if len(results) > 1:
        raise ValueError("Ожидался один заказ.")
    result = results[0] if results else root
    if result.get("CMD") != "GetOrder" or result.get("Status") != "Ok" or len(result.findall("Order")) != 1:
        raise ValueError("Нет однозначного результата GetOrder.")
    order = result.find("Order")
    if uuid.UUID(order.get("guid", "")) != guid:
        raise ValueError("Идентификаторы не совпадают.")
    if (order.get("paid"), order.get("finished"), order.get("unpaidSum")) != ("1", "1", "0"):
        raise ValueError("Заказ не закрыт или оплачен не полностью.")
    raw = order.get("orderSum", "")
    if not re.fullmatch(r"[0-9]{1,10}", raw) or not 100 <= int(raw) <= 1000000000:
        raise ValueError("Сумма вне диапазона.")
    return int(raw)


def lookup(guid, visit_id):
    if mode() == "demo":
        if guid != uuid.uuid5(uuid.NAMESPACE_URL, f"muller-local:{visit_id}"):
            raise ValueError("Используйте тестовый GUID этого визита.")
        payload = (f'<RK7QueryResult Status="Ok" CMD="GetOrder"><Order guid="{guid}" '
                   'paid="1" finished="1" unpaidSum="0" orderSum="125050"/></RK7QueryResult>').encode()
    else:
        payload = fetch(guid)
    return parse_order(payload, guid)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def reconcile(request, pk):
    if not is_manager(request.user):
        raise PermissionDenied
    link = get_object_or_404(MemberVisit.objects.select_related("visit"), pk=pk, visit__status="completed")
    ctx = dict(link=link, mode=mode(), guid=uuid.uuid5(uuid.NAMESPACE_URL, f"muller-local:{link.visit_id}") if mode()=="demo" else "")
    if request.method == "POST":
        try:
            guid = uuid.UUID(request.POST.get("guid", ""))
            ctx["guid"] = guid
            amount = lookup(guid, link.visit_id)
            stamp = [request.user.pk, link.pk, str(guid), amount, mode()]
            if KeeperMatch.objects.filter(guid=guid).exists():
                raise ValueError("Заказ уже учтён.")
            if request.POST.get("ticket"):
                expected = signing.loads(request.POST["ticket"], salt="rk-reconcile", max_age=180)
                if stamp != expected or request.POST.get("confirm") != "yes":
                    raise ValueError("Сверьте заказ ещё раз.")
                with operational_write():
                    link = get_object_or_404(MemberVisit, pk=pk, visit__status="completed")
                    if KeeperMatch.objects.filter(guid=guid).exists():
                        raise ValueError("Заказ уже учтён.")
                    receipt = settle(link, amount // 100, 0, actor=request.user, external_id=str(guid), kopecks=amount % 100)
                    KeeperMatch.objects.create(guid=guid, amount_minor=amount, receipt=receipt)
                messages.success(request, f"Визит №{link.visit_id} учтён." + (f" Начислено баллов: {receipt.earned}." if receipt.earned else ""))
                return redirect("member_desk")
            ctx.update(ticket=signing.dumps(stamp, salt="rk-reconcile"), amount=f"{amount//100},{amount%100:02d}")
        except (OSError, HTTPException, ET.ParseError, signing.BadSignature):
            ctx["error"] = "Не удалось подтвердить ответ или истёк срок сверки. Проверьте подключение и повторите."
        except ValueError as exc:
            ctx["error"] = str(exc) if any("а" <= c.lower() <= "я" for c in str(exc)) else "Проверьте GUID и параметры подключения."
    return render(request, "member/keeper.html", ctx)
