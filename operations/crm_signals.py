from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import Customer, GuestRequest


@receiver(post_delete, sender=GuestRequest)
def remove_orphan_customer(sender, instance, using, **kwargs):
    # Политика хранения заявок применяется и к карточке с предпочтениями:
    # если последняя связанная заявка удалена, карточка больше не нужна.
    if instance.customer_id and not GuestRequest.objects.using(using).filter(customer_id=instance.customer_id).exists():
        Customer.objects.using(using).filter(pk=instance.customer_id).delete()
