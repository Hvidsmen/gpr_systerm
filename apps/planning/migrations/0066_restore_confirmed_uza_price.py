from datetime import date
from decimal import Decimal

from django.db import migrations


WORK_NAME = 'Расключение кабельных линий на УЗА (в том числе сборка шкафов и прокладка линий внутри КТПЛП)'
COMPLEX_OBJECT_NAME = 'УЗА 26'
CONFIRMED_PRICE = Decimal('3269.35')


def restore_confirmed_price(apps, schema_editor):
    ProjectWork = apps.get_model('works', 'ProjectWork')
    WorkPrice = apps.get_model('works', 'WorkPrice')
    EstimateReviewEvent = apps.get_model('planning', 'EstimateReviewEvent')

    # Every price saved by the estimator has an immutable CHANGE event.  Use
    # the latest event for each work to restore all remaining zeroed catalogue
    # caches, including batch changes whose WorkPrice row starts in the future.
    event_prices = {}
    for details in EstimateReviewEvent.objects.filter(action='CHANGE').order_by('pk').values_list('details', flat=True).iterator(chunk_size=500):
        if not isinstance(details, dict) or not isinstance(details.get('price'), dict):
            continue
        try:
            work_id = int(details.get('work'))
            amount = Decimal(str(details['price'].get('price')))
            effective = date.fromisoformat(str(details['price'].get('effective_from')))
        except (ArithmeticError, TypeError, ValueError):
            continue
        if amount > 0:
            event_prices[work_id] = (amount, effective)
    for work in ProjectWork.objects.filter(pk__in=event_prices, unit_price=0).iterator():
        amount, effective = event_prices[work.pk]
        if not WorkPrice.objects.filter(work_id=work.pk, price=amount, effective_from=effective).exists():
            WorkPrice.objects.create(
                company_id=work.company_id,
                work_id=work.pk,
                price=amount,
                effective_from=effective,
                reason='Восстановление цены из истории проверки сметчика',
            )
        ProjectWork.objects.filter(pk=work.pk).update(unit_price=amount)

    # This one confirmed value predates every surviving history source, so it
    # is restored explicitly from the recorded user evidence.
    works = ProjectWork.objects.filter(
        complex_object__name__iexact=COMPLEX_OBJECT_NAME,
        name__iexact=WORK_NAME,
        unit_price=0,
    )
    for work in works.iterator():
        WorkPrice.objects.create(
            company_id=work.company_id,
            work_id=work.pk,
            price=CONFIRMED_PRICE,
            effective_from=date.min,
            reason='Восстановление подтверждённой ранее цены 3 269,35 ₽',
        )
        ProjectWork.objects.filter(pk=work.pk).update(unit_price=CONFIRMED_PRICE)


class Migration(migrations.Migration):
    dependencies = [('planning', '0065_restore_catalogue_prices')]
    operations = [migrations.RunPython(restore_confirmed_price, migrations.RunPython.noop)]
