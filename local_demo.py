"""Loopback-only self-contained demo. Never load an existing restaurant's .env."""
import os
import secrets
import sys
import threading
from datetime import timedelta
from pathlib import Path


def main():
    root = Path(__file__).resolve().parent
    os.chdir(root)
    os.umask(0o077)
    demo = root / ".demo"
    demo.mkdir(mode=0o700, exist_ok=True)
    secret_file = demo / "secret"
    if not secret_file.exists():
        secret_file.write_text(secrets.token_urlsafe(56))
    os.environ.update(
        DJANGO_SETTINGS_MODULE="config.settings", MULLER_LOCAL="1", DJANGO_DEBUG="True",
        DJANGO_SECRET_KEY=secret_file.read_text().strip(), DB_ENGINE="sqlite", REDIS_URL="",
        SQLITE_DB_PATH=str(demo/"muller-demo.sqlite3"), DJANGO_CACHE_DIR=str(demo/"cache"),
        RATELIMIT_LOCK_FILE=str(demo/"lock"), DJANGO_HTTPS="False", DJANGO_SSL_REDIRECT="False",
        DJANGO_TRUST_PROXY_HEADERS="False", STAFF_MFA_REQUIRED="False", VAPID_PUBLIC_KEY="",
        MEMBER_DEV_CODES="1", MEMBER_SMS_URL="", RK7_URL="", VAPID_PRIVATE_KEY="",
    )
    import django
    django.setup()
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from django.db import connections, transaction
    from django.utils import timezone
    from operations.models import (ClubPromo, ClubRules, GuestRequest, Member, MemberVisit, HallTable)
    call_command("migrate", interactive=False, verbosity=0)
    with transaction.atomic():
        user, created = get_user_model().objects.get_or_create(username="demo-admin",
            defaults=dict(is_superuser=True, is_staff=True))
        password_file = demo/"admin-password"
        if created or not password_file.exists():
            password = secrets.token_urlsafe(14)
            user.set_password(password)
            user.save()
            password_file.write_text(password)
        member, new = Member.objects.get_or_create(identity="guest@example.test",
            defaults={"name":"Гость", "phone":"+79000000000", "reminders":True})
        from operations.models import HallEvent, GuestPortal
        site, fresh = GuestPortal.objects.get_or_create(pk=1, defaults={
            "headline":"Демонстрационный кабинет · откройте афишу и запишитесь на пробное событие.",
            "bowling":"Выберите удобное время для игры. В деморежиме дорожка доступна для компании до шести участников.",
            "billiards":"Для игры можно выбрать стол и добавить вторую услугу при оформлении заявки."})
        if fresh:
            for n, title, description in [
                    (3,"Демо · вечер живой музыки","Пример записи на выступление. Бронирование столика оформляется отдельно."),
                    (7,"Демо · встреча любителей боулинга","Тестовая регистрация участников. Дорожка автоматически не резервируется.")]:
                HallEvent.objects.create(title=title, description=description,capacity=24,
                    starts=(timezone.localtime()+timedelta(days=n)).replace(hour=19,minute=0,second=0,microsecond=0))
        if new:
            for service, label in [("table","Демо · стол"),("bowling","Демо · дорожка"),("billiards","Демо · бильярд")]:
                HallTable.objects.create(label=label, seats=6, online_service=service, x=45, y=620)
            ClubRules.objects.get_or_create(pk=1)
            ClubPromo.objects.create(code="MULLER50", points=0, public=True, gift_title="Демо · кофе в подарок", limit=100,
                                     expires=timezone.localdate()+timedelta(days=365))
            for days in (1, 2):
                v = GuestRequest.objects.create(name=member.name, phone=member.phone, service="table",
                    visit_date=timezone.localdate()-timedelta(days=days), visit_time="18:00",
                    guests=2, status="completed", consent_at=timezone.now())
                MemberVisit.objects.create(member=member, visit=v)
    if len(sys.argv)>1 and sys.argv[1].startswith("--catalog-"):
        from operations.demo_catalog import catalog
        from django.core.exceptions import ValidationError
        if len(sys.argv)!=3:
            raise SystemExit("Укажите папку с меню.")
        try:
            print("Количество позиций",catalog(sys.argv[1],sys.argv[2]))
        except (ValueError, ValidationError, OSError) as exc:
            raise SystemExit(str(exc)) from None
        return
    print("ЛОКАЛЬНЫЙ СТЕНД · Все оплаты и сообщения тестовые.")
    print("Гость  http://127.0.0.1:8000/my/  guest@example.test")
    print("Код входа появится здесь после запроса. На новом стенде в разделе «Клуб» доступна акция на кофе.")
    print("Персонал  http://127.0.0.1:8000/staff/guests/  demo-admin")
    print("Локальный пароль сотрудника хранится в .demo/admin-password", flush=True)
    if "--prepare" in sys.argv:
        return
    stop = threading.Event()

    def jobs():
        while not stop.wait(30):
            try:
                call_command("process_guest_jobs")
            except Exception:
                print("Не удалось проверить напоминания. Повтор через 30 с.", flush=True)
            finally:
                connections.close_all()

    threading.Thread(target=jobs, daemon=True).start()
    try:
        call_command("runserver", "127.0.0.1:8000", use_reloader=False)
    finally:
        stop.set()


if __name__ == "__main__":
    main()
