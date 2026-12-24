import os
from django.core.management.base import BaseCommand, CommandError
from operations.models import MemberVisit
from operations.member import PUSH_HOSTS
from urllib.parse import urlsplit


class Command(BaseCommand):
    help = "Отправить уведомления об изменениях статусов броней"

    def handle(self, *args, **kwargs):
        if not os.getenv("VAPID_PRIVATE_KEY") or not os.getenv("VAPID_CONTACT"):
            raise CommandError("Задайте VAPID_PRIVATE_KEY и VAPID_CONTACT.")
        from pywebpush import webpush, WebPushException
        sent = failed = 0
        for link in MemberVisit.objects.exclude(member__subscription={}).select_related("member", "visit").iterator():
            state = link.visit.status + "/" + link.visit.shift_state
            if state == link.notified:
                continue
            sub = link.member.subscription
            url = urlsplit(sub["endpoint"])
            if url.scheme != "https" or url.netloc not in PUSH_HOSTS:
                continue
            try:
                if link.notified:
                    webpush(subscription_info=sub, data="updated", vapid_private_key=os.environ["VAPID_PRIVATE_KEY"],
                            vapid_claims={"sub": os.environ["VAPID_CONTACT"]}, timeout=6)
                    sent += 1
                link.notified = state
                link.save(update_fields=["notified"])
            except WebPushException as exc:
                failed += 1
                if getattr(exc.response, "status_code", None) in (404, 410):
                    link.member.__class__.objects.filter(pk=link.member_id, subscription=sub).update(subscription={})
        self.stdout.write(f"sent={sent} failed={failed}")
