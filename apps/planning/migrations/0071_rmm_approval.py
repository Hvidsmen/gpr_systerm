from datetime import timedelta

from django.db import migrations, models
from django.utils import timezone


def add_pending_tasks(apps, schema_editor):
    """Add RMM to open rounds without changing already finalized history."""
    database = schema_editor.connection.alias
    Task = apps.get_model('planning', 'WorkTask')
    Event = apps.get_model('planning', 'WorkTaskEvent')
    User = apps.get_model('accounts', 'User')
    Assignment = apps.get_model('accounts', 'ApprovalAssignment')
    for owner_name, review_name, decision_name, owner_field, review_field, prefix, process in [
        ('GlobalPlanVersion', 'GlobalPlanReview', 'GlobalPlanDecision', 'version', 'review', 'approval', 'GPR'),
        ('DailySchedule', 'DailyScheduleReview', 'DailyScheduleDecision', 'schedule', 'schedule_review', 'smg-approval', 'SMG'),
    ]:
        Owner = apps.get_model('planning', owner_name)
        Review = apps.get_model('planning', review_name)
        Decision = apps.get_model('planning', decision_name)
        for owner in Owner.objects.using(database).filter(status='SUBMITTED').iterator():
            review = Review.objects.using(database).filter(
                **{owner_field + '_id': owner.pk}, number=owner.approval_round,
            ).first()
            if not review:
                continue
            approved = set(Decision.objects.using(database).filter(
                review=review, action='APPROVE',
            ).values_list('section', flat=True))
            if 'RMM' in approved or owner_field == 'version' and 'ESTIMATE' not in approved:
                continue

            assignments = Assignment.objects.using(database).filter(
                company_id=owner.company_id, process=process, stage_code='RMM', is_active=True,
            )
            scoped = list(assignments.filter(
                construction_object_id=owner.construction_object_id, camp_id__isnull=True,
            ).values_list('user_id', flat=True))
            if not scoped:
                scoped = list(assignments.filter(
                    construction_object_id__isnull=True, camp_id__isnull=True,
                ).values_list('user_id', flat=True))
            people = list(User.objects.using(database).filter(
                pk__in=scoped, company_id=owner.company_id, is_active=True,
            ).values_list('pk', flat=True))
            if not people:
                candidates = list(User.objects.using(database).filter(
                    company_id=owner.company_id, is_active=True, role__code='RMM_SERVICE',
                ).values_list('pk', flat=True)[:2])
                people = candidates if len(candidates) == 1 else [None]

            for index, person_id in enumerate(dict.fromkeys(people)):
                key = f'{prefix}:{review.pk}:RMM'
                if index:
                    key += f':user:{person_id}'
                task, created = Task.objects.using(database).get_or_create(
                    company_id=owner.company_id,
                    key=key,
                    defaults={
                        'kind': 'APPROVAL',
                        'title': 'Согласовать дневной СМГ: Служба РММ' if owner_field == 'schedule' else 'Согласовать план: Служба РММ',
                        'target_role': 'RMM_SERVICE',
                        'assigned_to_id': person_id,
                        'created_by_id': review.submitted_by_id,
                        'construction_object_id': owner.construction_object_id,
                        owner_field + '_id': owner.pk,
                        review_field + '_id': review.pk,
                        'due_date': timezone.localdate() + timedelta(days=2),
                        'description': f'Раунд {review.number}. Раздел: Служба РММ.',
                    },
                )
                if created:
                    Event.objects.using(database).create(
                        company_id=owner.company_id,
                        task=task,
                        action='Создано',
                        text='Добавлено параллельное согласование Службой РММ.',
                    )
            for old in Task.objects.using(database).filter(
                **{review_field: review}, kind='APPROVAL', target_role='CEO', status__in=['OPEN', 'IN_REVIEW'],
            ):
                old.status = 'SUPERSEDED'
                old.save(using=database, update_fields=['status', 'updated_at'])
                Event.objects.using(database).create(
                    company_id=owner.company_id,
                    task=old,
                    action='Заменено / отменено',
                    text='Требуется согласование Службы РММ.',
                )


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0060_sentemail'),
        ('planning', '0070_planpreparation_approval_route'),
    ]

    operations = [
        migrations.AlterField(
            model_name='globalplandecision',
            name='section',
            field=models.CharField(
                choices=[
                    ('ESTIMATE', 'Сметчик'),
                    ('PROJECT', 'Руководитель проекта / начальник участка'),
                    ('PRODUCTION', 'Работы'),
                    ('HR', 'Должность'),
                    ('TECH', 'Техника и ГСМ'),
                    ('RMM', 'Служба РММ'),
                    ('SECURITY', 'Служба безопасности'),
                    ('SBO', 'Служба СБО'),
                    ('CEO', 'Генеральный директор'),
                    ('PLANNER', 'Подготовка'),
                ],
                max_length=20,
                verbose_name='Раздел',
            ),
        ),
        migrations.RunPython(add_pending_tasks, migrations.RunPython.noop),
    ]
