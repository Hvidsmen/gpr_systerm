"""Sequential approval route for personnel recruitment requests."""
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.approval_assignments import assignees, authorized
from apps.planning.models import WorkTask
from apps.planning.task_services import ensure, state
from .models import RecruitmentEvent, RecruitmentRequest


ROUTE = (
    ('PROJECT', 'Руководитель проекта / начальник участка', 'MANAGER'),
    ('LABOR', 'Главный эксперт по экономике труда и заработной плате', 'LABOR_ECONOMIST'),
)
ROUTE_LABELS = {code: label for code, label, _ in ROUTE}
ROUTE_ROLES = {code: role for code, _, role in ROUTE}
STATUS_STAGE = {'PROJECT_APPROVAL': 'PROJECT', 'LABOR_APPROVAL': 'LABOR'}


def initial_route():
    return {
        code: {
            'status': 'PENDING' if index == 0 else 'WAITING',
            'actor': '', 'actor_id': None, 'at': '', 'comment': '',
        }
        for index, (code, _, _) in enumerate(ROUTE)
    }


def route_for(row):
    route = initial_route()
    for code, value in (row.approval_route or {}).items():
        if code in route and isinstance(value, dict):
            route[code].update(value)
    return route


def route_summary(row):
    route = route_for(row)
    return [dict(code=code, label=label, role=role, **route[code]) for code, label, role in ROUTE]


def current_stage(row):
    return STATUS_STAGE.get(row.approval_status)


def task_prefix(row):
    return f'personnel-recruitment-approval:{row.pk}:{row.approval_round}:'


def task_key(row, stage):
    return task_prefix(row) + stage


def task_request_id(task):
    prefix = 'personnel-recruitment-approval:'
    if not task.key.startswith(prefix):
        return None
    value = task.key.removeprefix(prefix).split(':', 1)[0]
    return int(value) if value.isdecimal() else None


def active_task(row):
    stage = current_stage(row)
    if not stage:
        return None
    return WorkTask.objects.filter(company=row.company, key=task_key(row, stage), status='OPEN').first()


def can_decide(user, row, stage=None):
    stage = stage or current_stage(row)
    if not stage:
        return False
    from apps.accounts.approval_routes import selected_ids
    selected = selected_ids(row, 'RECRUITMENT', stage)
    return authorized(user, 'RECRUITMENT', stage, ROUTE_ROLES[stage],
        construction_object=row.construction_object, selected_user_ids=selected)


def _event(row, actor, description):
    RecruitmentEvent.objects.create(company=row.company, request=row, actor=actor, description=description)


def _sync_task(row):
    stage = current_stage(row)
    if not stage:
        return None
    label = ROUTE_LABELS[stage]
    role = ROUTE_ROLES[stage]
    from apps.accounts.approval_routes import selected_ids
    selected = selected_ids(row, 'RECRUITMENT', stage)
    if selected is None:
        owners = assignees(row.company, 'RECRUITMENT', stage, role,
            construction_object=row.construction_object)
    else:
        from apps.accounts.models import User
        users = {user.pk: user for user in User.objects.filter(company=row.company, pk__in=selected,
            is_active=True, archived_at__isnull=True)}
        owners = [users[pk] for pk in selected if pk in users]
    owner = owners[0] if len(owners) == 1 else None
    task = ensure(row.company, task_key(row, stage), kind='APPROVAL',
        title=f'Согласовать заявку на подбор №{row.pk}',
        description=(f'Заявка на подбор: {row.position}, требуется {row.quantity}. '
            f'Этап: {label}.'),
        assigned_to=owner, target_role=role, created_by=row.created_by,
        construction_object=row.construction_object,
        due_date=timezone.localdate() + timedelta(days=2))
    if task.status != 'OPEN':
        state(task, 'OPEN', text='Начат новый этап согласования заявки на подбор.')
    if task.assigned_to_id != (owner.pk if owner else None) or task.target_role != role:
        task.assigned_to = owner
        task.target_role = role
        task.started_at = None
        task.save(update_fields=['assigned_to', 'target_role', 'started_at', 'updated_at'])
    from apps.accounts.approval_mail import queue_task
    for approver in owners:
        queue_task(task, 'RECRUITMENT', stage, approver)
        from apps.accounts.approval_routes import current_instance, link_task
        instance = current_instance(row, 'RECRUITMENT')
        if instance:
            link_task(instance, stage, approver, task)
    return task


def cancel_tasks(row, actor, reason=''):
    for task in WorkTask.objects.filter(company=row.company,
            key__startswith=f'personnel-recruitment-approval:{row.pk}:', status='OPEN'):
        state(task, 'SUPERSEDED', actor, reason or 'Заявка отменена.')


@transaction.atomic
def submit(row, actor, selections=None):
    row = RecruitmentRequest.objects.select_for_update().get(pk=row.pk, company=actor.company)
    if row.cancelled_at or row.completed_at or row.closed_at:
        raise ValidationError('Закрытую, выполненную или отменённую заявку нельзя отправить на согласование.')
    if row.approval_status in {'PROJECT_APPROVAL', 'LABOR_APPROVAL'}:
        raise ValidationError('Заявка уже находится на согласовании.')
    WorkTask.objects.filter(company=row.company,
        key__startswith=f'personnel-recruitment-approval:{row.pk}:', status='OPEN').update(
            status='SUPERSEDED', updated_at=timezone.now())
    row.approval_round += 1
    row.approval_status = 'PROJECT_APPROVAL'
    row.approval_route = initial_route()
    row.approved_by = None
    row.approved_at = None
    row.save(update_fields=['approval_round', 'approval_status', 'approval_route',
        'approved_by', 'approved_at', 'updated_at'])
    from apps.accounts.approval_routes import start
    start(row, 'RECRUITMENT', actor, selections, row.approval_round)
    _event(row, actor, f'Заявка отправлена на согласование. Раунд {row.approval_round}.')
    _sync_task(row)
    return row


@transaction.atomic
def decide(user, row, approved, comment='', stage=None):
    row = RecruitmentRequest.objects.select_for_update().select_related(
        'company', 'construction_object', 'created_by').get(pk=row.pk, company=user.company)
    if row.cancelled_at or row.completed_at or row.closed_at:
        raise ValidationError('Закрытую, выполненную или отменённую заявку согласовать нельзя.')
    current = current_stage(row)
    if not current or row.approval_status not in {'PROJECT_APPROVAL', 'LABOR_APPROVAL'}:
        raise ValidationError('Этот этап согласования уже завершён или ещё не начался.')
    if stage and stage != current:
        raise ValidationError('Согласующий этап был изменён. Обновите страницу.')
    if not can_decide(user, row, current):
        raise PermissionDenied('Вы не назначены согласующим этого этапа.')
    comment = ' '.join((comment or '').split())
    if not approved and not comment:
        raise ValidationError('При возврате на доработку укажите причину.')
    from apps.accounts.approval_routes import current_instance, decision as unified_decision
    instance = current_instance(row, 'RECRUITMENT')
    if instance:
        unified_decision(instance, current, user, approved, comment)
        instance_stage = instance.stages.get(code=current)
        if approved and instance_stage.status == 'PENDING':
            _event(row, user, f'{ROUTE_LABELS[current]}: решение сотрудника сохранено, ожидаются остальные согласующие этапа.')
            _sync_task(row)
            return row
    route = route_for(row)
    route[current].update(
        status='APPROVED' if approved else 'RETURNED',
        actor=user.full_name or user.username,
        actor_id=user.pk,
        at=timezone.now().isoformat(),
        comment=comment,
    )
    task = WorkTask.objects.filter(company=row.company, key=task_key(row, current)).first()
    if task:
        state(task, 'DONE', user, comment or 'Согласовано.')
    if not approved:
        row.approval_status = 'RETURNED'
        row.approval_route = route
        row.save(update_fields=['approval_status', 'approval_route', 'updated_at'])
        _event(row, user, f'{ROUTE_LABELS[current]} вернул заявку на доработку. Причина: {comment}')
        return row
    if current == 'PROJECT':
        route['LABOR']['status'] = 'PENDING'
        row.approval_status = 'LABOR_APPROVAL'
        description = 'Заявка согласована руководителем проекта / начальником участка.'
    else:
        row.approval_status = 'APPROVED'
        row.approved_by = user
        row.approved_at = timezone.now()
        description = 'Заявка окончательно согласована главным экспертом по экономике труда и заработной плате.'
    row.approval_route = route
    row.save(update_fields=['approval_status', 'approval_route', 'approved_by', 'approved_at', 'updated_at'])
    _event(row, user, description + (f' Комментарий: {comment}' if comment else ''))
    if row.approval_status == 'LABOR_APPROVAL':
        _sync_task(row)
    return row
