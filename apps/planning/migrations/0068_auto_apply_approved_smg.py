from django.db import migrations
from django.utils import timezone


def auto_apply_approved_smg(apps, schema_editor):
    DailySchedule = apps.get_model('planning', 'DailySchedule')
    WorkTask = apps.get_model('planning', 'WorkTask')
    approved_ids = list(DailySchedule.objects.filter(status='APPROVED').values_list('pk', flat=True))
    if not approved_ids:
        return
    DailySchedule.objects.filter(pk__in=approved_ids).update(status='APPLIED', updated_at=timezone.now())
    WorkTask.objects.filter(
        schedule_id__in=approved_ids,
        kind='SUBMISSION',
        status__in=['OPEN', 'IN_REVIEW'],
        key__startswith='smg-apply:',
    ).update(status='DONE')


class Migration(migrations.Migration):
    dependencies = [('planning', '0067_restore_prices_from_test_database')]
    operations = [migrations.RunPython(auto_apply_approved_smg, migrations.RunPython.noop)]
