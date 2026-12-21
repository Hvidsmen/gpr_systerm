"""Explicit planner ownership for GPR and SMG plans."""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, Q, When

from apps.accounts.models import User
from core.permissions import require_roles
from .models import DailySchedule, WorkTask


def _eligible_planners(company_id, object_id):
    # Production-only assignments limit the scope but do not grant planning access.
    return User.objects.filter(company_id=company_id, is_active=True).filter(
        Q(role__code='PLANNER') | Q(access_group__role__code='PLANNER')
        | Q(access_groups__role__code='PLANNER')
    ).filter(
        Q(assigned_objects=object_id)
        | Q(assigned_objects__isnull=True, production_additional_objects__isnull=True)
    ).distinct().order_by(
        Case(When(assigned_objects__isnull=True, then=1), default=0),
        'last_name', 'first_name', 'username',
    )


def eligible_planners(owner):
    return _eligible_planners(owner.company_id, owner.construction_object_id)


def eligible_planners_for(construction_object):
    return _eligible_planners(construction_object.company_id, construction_object.pk)


def default_planner(user, construction_object, inherited=None):
    candidates = eligible_planners_for(construction_object)
    if inherited and candidates.filter(pk=inherited.pk).exists():
        return inherited
    if candidates.filter(pk=user.pk).exists():
        return user
    return candidates.first()


def responsible_planner(owner):
    candidates = eligible_planners(owner)
    if owner.planner_id and candidates.filter(pk=owner.planner_id).exists():
        return owner.planner
    return candidates.first()


def planning_tasks(owner):
    relation = {'schedule': owner} if isinstance(owner, DailySchedule) else {'version': owner}
    return WorkTask.objects.filter(**relation, status__in={'OPEN', 'IN_REVIEW'}).filter(
        Q(kind='SUBMISSION')
        | Q(kind='MANUAL', key__startswith='smg-repair:')
        | Q(kind='MANUAL', key__startswith='repair:')
        | Q(kind='REMARK', key__startswith='prepare-return:')
    )


@transaction.atomic
def assign(user, owner, planner):
    require_roles(user, {'ADMIN'})
    model = type(owner)
    owner = model.objects.select_for_update().select_related('planner').get(
        pk=owner.pk, company=user.company)
    if not eligible_planners(owner).filter(pk=planner.pk).exists():
        raise ValidationError('Выберите активного планировщика с доступом к плану этого объекта.')
    previous = owner.planner
    if previous and previous.pk == planner.pk:
        return owner, 0
    owner.planner = planner
    owner.save(update_fields=['planner', 'updated_at'])

    from .task_services import event
    changed = 0
    for task in planning_tasks(owner).select_for_update().select_related('assigned_to'):
        if task.assigned_to_id == planner.pk and not task.target_role:
            continue
        task.assigned_to = planner
        task.target_role = ''
        task.save(update_fields=['assigned_to', 'target_role', 'updated_at'])
        event(task, user, 'Переназначено', f'Ответственный планировщик: {planner.full_name}.')
        notice = getattr(task, 'email_notice', None)
        if notice:
            notice.intended_user = planner
            notice.intended_email = planner.email
            notice.intended_role = ''
            notice.save(update_fields=['intended_user', 'intended_email', 'intended_role', 'updated_at'])
        changed += 1

    from apps.audit.models import AuditLog
    AuditLog.objects.create(
        user=user, action='UPDATE', entity_type=owner._meta.label,
        entity_id=str(owner.pk),
        old_value={'planner_id': previous.pk if previous else None},
        new_value={'planner_id': planner.pk},
        comment='Изменён ответственный планировщик плана.',
    )
    return owner, changed
