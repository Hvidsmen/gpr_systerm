from datetime import date

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def backfill_personal_data(apps, schema_editor):
    Request = apps.get_model('personnel', 'MovementReviewRequest')
    rows = Request.objects.select_related('person__employee', 'pool_candidate').filter(
        models.Q(birth_date__isnull=True) | models.Q(passport='')
    )
    changed = []
    for row in rows.iterator(chunk_size=500):
        source = (row.pool_candidate.source_data or {}) if row.pool_candidate_id else {}
        employee = row.person.employee if row.person_id and row.person.employee_id else None
        card = (employee.zup_card or {}) if employee else {}
        if row.birth_date is None:
            raw = source.get('birth_date') or card.get('birth_date')
            try:
                row.birth_date = date.fromisoformat(str(raw)[:10]) if raw else None
            except (TypeError, ValueError):
                pass
        if not row.passport:
            row.passport = str(source.get('passport') or '').strip()[:100]
        if row.birth_date is not None or row.passport:
            changed.append(row)
    if changed:
        Request.objects.bulk_update(changed, ['birth_date', 'passport'], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [('personnel', '0075_movement_request_restore_state')]

    operations = [
        migrations.AddField(model_name='movementreviewrequest', name='birth_date',
            field=models.DateField(blank=True, null=True, verbose_name='Дата рождения')),
        migrations.AddField(model_name='movementreviewrequest', name='passport',
            field=models.CharField(blank=True, max_length=100, verbose_name='Серия и номер паспорта')),
        migrations.AddField(model_name='movementreviewrequest', name='hub_transport',
            field=models.CharField(blank=True, choices=[('SHIFT_BUS','Вахтовый автобус'),('OFF_ROAD','Вездеходная техника'),('HELICOPTER','Вертолётный перелёт'),('BLIZNYAK','Близняк'),('SP4','СП-4'),('HOVERCRAFT','Воздушная подушка')], max_length=20, verbose_name='Вид транспорта из ОП Дудинка')),
        migrations.AddField(model_name='movementreviewrequest', name='cancellation_kind',
            field=models.CharField(blank=True, choices=[('PLANS_CHANGED','Поездка больше не требуется'),('RESCHEDULED','Изменились сроки поездки'),('DATA_ERROR','Ошибка в заявке'),('NO_SHOW_EXCUSED','Не прибыл по уважительной причине'),('NO_SHOW_UNEXCUSED','Не прибыл без уважительной причины'),('OTHER','Другая причина')], max_length=24, verbose_name='Вид причины отмены')),
        migrations.AddField(model_name='movementreviewrequest', name='withholding_statement_required',
            field=models.BooleanField(default=False, verbose_name='Требуется заявление на удержание')),
        migrations.AddField(model_name='movementreviewrequest', name='withholding_statement_received_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Заявление на удержание получено')),
        migrations.AddField(model_name='movementreviewrequest', name='withholding_statement_received_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='Заявление на удержание принял')),
        migrations.RunPython(backfill_personal_data, migrations.RunPython.noop),
    ]
