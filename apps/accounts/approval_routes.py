"""Unified approval templates, immutable document routes and reassignment audit."""
from collections import OrderedDict

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.permissions import role_codes
from .approval_assignments import PLAN_PROCESSES, assignments
from .models import (
    ApprovalAssignment, ApprovalNotice, ApprovalRouteAssignee, ApprovalRouteEvent,
    ApprovalRouteInstance, ApprovalRouteInstanceStage, ApprovalRouteTemplate,
    ApprovalStageTemplate,
)


DEFAULT_STAGES = {
    'GPR': [
        ('PROJECT', 'Руководитель проекта / начальник участка', 10, 'PARALLEL', 'PLAN_SERVICES', 'ANY', True),
        ('PRODUCTION', 'Работы', 10, 'PARALLEL', 'PLAN_SERVICES', 'ANY', True),
        ('HR', 'Должности', 10, 'PARALLEL', 'PLAN_SERVICES', 'ANY', True),
        ('TECH', 'Техника и ГСМ', 10, 'PARALLEL', 'PLAN_SERVICES', 'ANY', True),
        ('RMM', 'Служба РММ', 10, 'PARALLEL', 'PLAN_SERVICES', 'ANY', True),
        ('SECURITY', 'Служба безопасности', 10, 'PARALLEL', 'PLAN_SERVICES', 'ANY', True),
        ('SBO', 'Служба СБО', 10, 'PARALLEL', 'PLAN_SERVICES', 'ANY', True),
        ('CEO', 'Финальное утверждение', 20, 'SEQUENTIAL', '', 'ANY', True),
    ],
    'RECRUITMENT': [
        ('PROJECT', 'Руководитель проекта или начальник участка', 10, 'SEQUENTIAL', '', 'ANY', True),
        ('LABOR', 'Главный эксперт по экономике труда и заработной плате', 20, 'SEQUENTIAL', '', 'ANY', True),
    ],
    'MOVEMENT': [
        ('MANAGER', 'Руководитель проекта или начальник участка', 10, 'SEQUENTIAL', '', 'ANY', True),
        ('PEREVAKHTA_SPECIALIST', 'Специалист перевахты', 20, 'SEQUENTIAL', '', 'ANY', True),
        ('SBO', 'СБО', 30, 'PARALLEL', 'MOVEMENT_SERVICES', 'ANY', True),
        ('RMM', 'РММ', 30, 'PARALLEL', 'MOVEMENT_SERVICES', 'ANY', True),
        ('MECHANIZATION', 'Механизация', 30, 'PARALLEL', 'MOVEMENT_SERVICES', 'ANY', True),
        ('DINING', 'Столовая', 30, 'PARALLEL', 'MOVEMENT_SERVICES', 'ANY', True),
        ('AHO', 'АХО', 30, 'PARALLEL', 'MOVEMENT_SERVICES', 'ANY', True),
        ('DUDINKA_HEAD', 'Руководитель ОП Дудинка', 30, 'PARALLEL', 'MOVEMENT_SERVICES', 'ANY', True),
        ('DUDINKA_SECURITY_DEPUTY', 'Безопасность ОП Дудинка', 30, 'PARALLEL', 'MOVEMENT_SERVICES', 'ANY', True),
        ('CHIEF_MECHANIC', 'Главный механик', 30, 'PARALLEL', 'MOVEMENT_SERVICES', 'ANY', True),
        ('PARAMEDIC', 'Фельдшер', 30, 'PARALLEL', 'MOVEMENT_SERVICES', 'ANY', True),
        ('PERSONNEL_SPECIALIST', 'Специалист по персоналу', 30, 'PARALLEL', 'MOVEMENT_SERVICES', 'ANY', True),
        ('LABOR_ECONOMIST', 'Эксперт по экономике труда и заработной плате', 30, 'PARALLEL', 'MOVEMENT_SERVICES', 'ANY', True),
    ],
}


def settings_process(process):
    return 'GPR' if process in PLAN_PROCESSES else process


def active_templates(company):
    """Prefer GPR for new launches, retaining an SMG-only company's existing graph."""
    routes = ApprovalRouteTemplate.objects.filter(company=company, is_active=True)
    return routes.exclude(process='SMG', company_id__in=routes.filter(process='GPR').values('company_id'))


def ensure_template(company, process, actor=None):
    labels = dict(ApprovalAssignment.PROCESS_CHOICES)
    process = settings_process(process)
    if process == 'GPR':
        route = active_templates(company).filter(process__in=PLAN_PROCESSES).first()
    else:
        route = ApprovalRouteTemplate.objects.filter(company=company, process=process, is_active=True).first()
    if route:
        return route
    route = ApprovalRouteTemplate.objects.create(company=company, process=process,
        name=labels[process], changed_by=actor)
    for code, name, position, launch, parallel, decision, required in DEFAULT_STAGES[process]:
        stage = ApprovalStageTemplate.objects.create(route=route, code=code, name=name, position=position,
            launch_mode=launch, parallel_group=parallel, decision_rule=decision, is_required=required)
        if process == 'MOVEMENT' and code in {'SBO', 'RMM', 'MECHANIZATION', 'DINING', 'AHO'}:
            from apps.resources.models import BrigadeGroup
            group_name = 'Водительский состав' if code in {'RMM', 'MECHANIZATION'} else 'СБО'
            group = BrigadeGroup.objects.filter(company=company, name=group_name).first()
            if group:
                stage.position_groups.add(group)
            stage.include_ungrouped = True
            stage.save(update_fields=['include_ungrouped', 'updated_at'])
    return route


def document_scope(document):
    construction_object = getattr(document, 'construction_object', None)
    camp = getattr(document, 'camp', None)
    if document.__class__.__name__ == 'MovementReviewRequest':
        camp = document.to_camp if document.kind in {'ARRIVAL', 'TRANSFER'} else document.from_camp
    return construction_object, camp


def document_position_group_id(document):
    position = getattr(document, 'position_ref', None)
    if document.__class__.__name__ == 'MovementReviewRequest':
        employee = document.person.employee if document.person_id and document.person.employee_id else None
        position = employee.position if employee and employee.position_id else None
    if not position:
        return None
    try:
        return position.planning_mapping.brigade.group_id
    except (AttributeError, ObjectDoesNotExist):
        return None


def _object_matches(stage, document_object):
    if not stage.construction_object_id:
        return True
    current = document_object
    while current:
        if current.pk == stage.construction_object_id:
            return True
        current = current.parent if getattr(current, 'parent_id', None) else None
    return False


def stage_applies(stage, document):
    construction_object, camp = document_scope(document)
    if not _object_matches(stage, construction_object):
        return False
    if stage.camp_id and stage.camp_id != getattr(camp, 'pk', camp):
        return False
    group_ids = set(stage.position_groups.values_list('pk', flat=True))
    if not group_ids and not stage.include_ungrouped:
        return True
    group_id = document_position_group_id(document)
    return stage.include_ungrouped if group_id is None else group_id in group_ids


def stage_pool(stage, document, *, include_all=False):
    from .approval_availability import available_approvers
    if stage.route.process in {'GPR', 'SMG'}:
        try:
            from apps.accounts.approval_assignments import stage as stage_definition
            from apps.planning.approval_route import pool as planning_pool
            expected = stage_definition(stage.route.process, stage.code)[1]
            if stage.decision_rule == 'LEAD_ONE':
                # Never expand a missing scoped pool to everyone with the same role.
                rows = assignments(document.company, stage.route.process, stage.code,
                                   construction_object=document.construction_object)
                allowed = {row.user_id for row in rows}
                return [u for u in planning_pool(document, stage.code, expected, include_all=include_all) if u.pk in allowed], rows
            return planning_pool(document, stage.code, expected, include_all=include_all), []
        except (ValidationError, AttributeError):
            pass
    construction_object, camp = document_scope(document)
    rows = assignments(document.company, stage.route.process, stage.code,
        construction_object=construction_object, camp=camp)
    people = OrderedDict()
    for row in rows:
        if row.user.is_active and not row.user.archived_at and row.user.company_id == document.company_id:
            people[row.user_id] = row.user
    return available_approvers(people.values(), document.company, include_all=include_all), rows


def stage_defaults(stage, document):
    pool, rows = stage_pool(stage, document)
    defaults = {row.user_id for row in rows if row.is_default}
    selected = [user for user in pool if user.pk in defaults]
    return selected or (pool if len(pool) == 1 else [])


def route_preview(document, process, selections=None, *, actor=None):
    from .approval_availability import can_override
    manual = can_override(actor, document.company)
    route = ensure_template(document.company, process)
    selections = selections or {}
    result = []
    from .approval_graphs import execution_plan
    revision, graph_stages = execution_plan(route, document)
    # Version 1 is generated automatically during migration. Keep unconfigured legacy stages
    # skipped until an administrator publishes the first validated graph version.
    legacy_initial = revision.number == 1 and not revision.based_on_id
    wave_counts = {}
    for _, wave in graph_stages:
        wave_counts[wave] = wave_counts.get(wave, 0) + 1
    for node, wave in graph_stages:
        stage = node.stage
        if not stage.is_active:
            continue
        applies = stage_applies(stage, document)
        pool, members = stage_pool(stage, document, include_all=True) if applies else ([], [])
        # An empty mechanization branch is dormant. Attendance filtering must
        # never bypass a configured approval when everyone is absent.
        if process == 'MOVEMENT' and stage.code == 'MECHANIZATION' and not members:
            applies = False
        primary_ids = {user.pk for user in pool}
        legacy_extra = []
        if (legacy_initial and process == 'MOVEMENT' and stage.code == 'MANAGER' and applies
                and stage.decision_rule != 'LEAD_ONE'):
            construction_object, camp = document_scope(document)
            legacy_extra = [row.user for row in assignments(document.company, process, 'SITE_CHIEF',
                construction_object=construction_object, camp=camp)
                if row.user.is_active and not row.user.archived_at]
            pool = list(OrderedDict((user.pk, user) for user in [*pool, *legacy_extra]).values())
            from .approval_availability import available_approvers
            pool = available_approvers(pool, document.company, include_all=True)
        requested = selections.get(stage.code)
        override_ids = {int(v) for v in (requested or []) if str(v).isdecimal()} if manual else set()
        configured_pool = pool
        pool = [person for person in pool if person.approval_available or person.pk in override_ids]
        legacy_extra = [user for user in legacy_extra if user in pool]
        legacy_unconfigured = (legacy_initial and applies and not configured_pool and
            not ApprovalAssignment.objects.filter(company=document.company, process=process,
                stage_code=stage.code).exists())
        if not applies:
            selected = []
        elif applies and stage.decision_rule == 'LEAD_ONE':
            # The initiator cannot remove the mandatory voter or narrow the second group.
            selected = list({person.pk: person for person in pool}.values())
            if stage.lead_user_id not in {person.pk for person in selected}:
                raise ValidationError(f'Этап «{stage.name}». Обязательный согласующий недоступен. '
                                      'Выберите замену в настройках этапа.')
            if len(selected) < 2:
                raise ValidationError(f'Этап «{stage.name}». Нужен ещё один доступный согласующий.')
        elif requested is None:
            defaults = {row.user_id for row in members if row.is_default}
            primary = [u for u in pool if u.pk in primary_ids]
            selected = [u for u in primary if u.pk in defaults] or (primary if len(primary) == 1 else [])
            if legacy_extra:
                selected = list(OrderedDict((user.pk, user) for user in [*selected, *legacy_extra]).values())
        else:
            ids = [int(value) for value in requested if str(value).isdigit()]
            allowed = {user.pk: user for user in pool}
            if not set(ids) <= allowed.keys():
                raise ValidationError(f'Для этапа «{stage.name}» выбран сотрудник вне допустимого пула.')
            selected = [allowed[pk] for pk in ids]
        missing = applies and stage.is_required and not selected and not legacy_unconfigured
        result.append({'stage': stage, 'code': stage.code, 'label': stage.name, 'applies': applies,
            'pool': pool, 'selected': selected, 'missing': missing,
            'node_key': node.key, 'graph_revision': revision,
            'position': wave * 10,
            'launch_mode': 'PARALLEL' if wave_counts[wave] > 1 else 'SEQUENTIAL',
            'parallel_group': f'GRAPH_WAVE_{wave}' if wave_counts[wave] > 1 else '',
            'status': 'SKIPPED' if not applies or not selected and (not stage.is_required or legacy_unconfigured) else 'WAITING'})
    return result


def require_route(document, process, selections=None, *, actor=None):
    rows = route_preview(document, process, selections, actor=actor)
    missing = [row['label'] for row in rows if row['missing']]
    if missing:
        raise ValidationError('Перед запуском выберите согласующих: ' + ', '.join(missing) + '.')
    return rows


def document_identity(document, process):
    if process == 'GPR':
        return 'planning.GlobalPlanVersion', str(document.pk), document.title or f'ГПР v{document.version_number}', reverse('planning:global_detail', args=[document.pk])
    if process == 'SMG':
        return 'planning.DailySchedule', str(document.pk), document.name or f'СМГ №{document.pk}', reverse('planning:daily_schedule_detail', args=[document.pk])
    if process == 'RECRUITMENT':
        return 'personnel.RecruitmentRequest', str(document.pk), f'Заявка на подбор №{document.pk} · {document.position}', reverse('personnel:recruitment_detail', args=[document.pk])
    return 'personnel.MovementReviewRequest', str(document.pk), f'{document.get_kind_display()} · {document.person.display_name}', reverse('personnel:movement_review_accept', args=[document.pk])


def _activate_first(instance):
    waiting = instance.stages.filter(status='WAITING').order_by('position', 'pk')
    first = waiting.first()
    if not first:
        return
    if first.launch_mode == 'PARALLEL':
        group = waiting.filter(launch_mode='PARALLEL')
        group = (group.filter(parallel_group=first.parallel_group) if first.parallel_group
            else group.filter(position=first.position, parallel_group=''))
        group.update(status='PENDING')
    else:
        waiting.filter(pk=first.pk).update(status='PENDING')


def _finish_or_advance(instance, actor):
    """Advance a completed wave, or finish it after collecting every return."""
    if instance.stages.filter(status='PENDING').exists():
        return
    if instance.stages.filter(status='RETURNED').exists():
        instance.status = 'RETURNED'
        instance.completed_at = timezone.now()
        instance.save(update_fields=['status', 'completed_at', 'updated_at'])
        return
    if instance.stages.filter(status='WAITING').exists():
        _activate_first(instance)
        return
    instance.status = 'APPROVED'
    instance.completed_at = timezone.now()
    instance.save(update_fields=['status', 'completed_at', 'updated_at'])
    ApprovalRouteEvent.objects.create(instance=instance, event='COMPLETE', actor=actor)


@transaction.atomic
def start(document, process, initiator, selections=None, round_number=1):
    rows = require_route(document, process, selections, actor=initiator)
    template = ensure_template(document.company, process, initiator)
    document_type, document_id, label, url = document_identity(document, process)
    previous = list(ApprovalRouteInstance.objects.select_for_update().filter(company=document.company, process=process,
        document_type=document_type, document_id=document_id, status='ACTIVE'))
    for old in previous:
        old.status = 'CANCELLED'; old.completed_at = timezone.now()
        old.save(update_fields=['status', 'completed_at', 'updated_at'])
        ApprovalRouteEvent.objects.create(instance=old, event='CANCEL', actor=initiator,
            comment='Запущен новый раунд согласования.')
    instance = ApprovalRouteInstance.objects.create(company=document.company, process=process, template=template,
        document_type=document_type, document_id=document_id, document_label=label, document_url=url,
        round=round_number, initiated_by=initiator)
    from .approval_graphs import revision_payload
    graph_revision = rows[0]['graph_revision'] if rows else None
    from .approval_availability import timesheet_day
    from .one_c_timesheets import coverage_run
    attendance_day = timesheet_day()
    attendance_run = coverage_run(document.company, attendance_day)
    snapshot = {'template_id': template.pk, 'process': process,
        'timesheet_day': attendance_day.isoformat(),
        'timesheet_run_id': str(attendance_run.pk) if attendance_run else None,
        'stages': [],
        'graph': revision_payload(graph_revision) if graph_revision else {}}
    for row in rows:
        source = row['stage']
        stage = ApprovalRouteInstanceStage.objects.create(instance=instance, template_stage=source,
            code=source.code, name=source.name, position=row['position'], launch_mode=row['launch_mode'],
            parallel_group=row['parallel_group'], decision_rule=source.decision_rule, lead_user_id=source.lead_user_id,
            is_required=source.is_required, node_key=row['node_key'], status=row['status'])
        for user in row['selected']:
            ApprovalRouteAssignee.objects.create(stage=stage, user=user)
        snapshot['stages'].append({'code': source.code, 'name': source.name, 'position': row['position'],
            'node_key': row['node_key'], 'launch_mode': row['launch_mode'], 'parallel_group': row['parallel_group'],
            'decision_rule': source.decision_rule, 'lead_user_id': source.lead_user_id, 'required': source.is_required,
            'pool': [user.pk for user in row['pool']], 'assignees': [user.pk for user in row['selected']],
            'attendance': [{'user_id': u.pk, 'note': u.approval_note, 'manual': not u.approval_available}
                           for u in row['selected']],
            'applies': row['applies']})
    instance.snapshot = snapshot
    instance.save(update_fields=['snapshot', 'updated_at'])
    _activate_first(instance)
    ApprovalRouteEvent.objects.create(instance=instance, event='START', actor=initiator,
        comment='Маршрут зафиксирован для документа.')
    return instance


def current_instance(document, process):
    document_type, document_id, _, _ = document_identity(document, process)
    return ApprovalRouteInstance.objects.filter(company=document.company, process=process,
        document_type=document_type, document_id=document_id).prefetch_related(
        'stages__assignees__user', 'events__actor', 'events__previous_user', 'events__new_user').first()


def selected_ids(document, process, stage_code):
    instance = current_instance(document, process)
    if not instance:
        return None
    stage = next((item for item in instance.stages.all() if item.code == stage_code), None)
    if not stage:
        return []
    return [row.user_id for row in stage.assignees.all() if row.is_active and row.status == 'PENDING']


@transaction.atomic
def decision(instance, stage_code, user, approved, comment=''):
    instance = ApprovalRouteInstance.objects.select_for_update().get(pk=instance.pk, company=user.company)
    stage = ApprovalRouteInstanceStage.objects.select_for_update().get(instance=instance, code=stage_code)
    if instance.status != 'ACTIVE' or stage.status != 'PENDING':
        raise ValidationError('Этот этап уже завершён или ещё не начался.')
    assignee = stage.assignees.select_for_update().filter(user=user, is_active=True, status='PENDING').first()
    if not assignee and (stage.decision_rule == 'LEAD_ONE' or 'ADMIN' not in role_codes(user)):
        raise PermissionDenied('Вы не назначены согласующим этого этапа.')
    comment = ' '.join((comment or '').split())
    if not approved and not comment:
        raise ValidationError('При возврате на доработку укажите причину.')
    if assignee:
        assignee.status = 'APPROVED' if approved else 'RETURNED'
        assignee.comment = comment
        assignee.decided_at = timezone.now()
        assignee.save(update_fields=['status', 'comment', 'decided_at', 'updated_at'])
        if assignee.task_id and instance.process in {'GPR', 'SMG'}:
            from apps.planning.models import WorkTask
            from apps.planning.task_services import state
            task = WorkTask.objects.filter(pk=assignee.task_id, company=instance.company, status='OPEN').first()
            if task:
                state(task, 'DONE' if approved else 'SUPERSEDED', user, comment or 'Решение сохранено.')
    if not approved:
        collect_parallel = instance.process in {'GPR', 'SMG'} and stage.launch_mode == 'PARALLEL'
        if not collect_parallel:
            stage.status = 'RETURNED'; instance.status = 'RETURNED'; instance.completed_at = timezone.now()
            stage.save(update_fields=['status', 'updated_at'])
            instance.save(update_fields=['status', 'completed_at', 'updated_at'])
            ApprovalRouteEvent.objects.create(instance=instance, stage=stage, event='RETURN', actor=user, comment=comment)
            return instance
        remaining = stage.assignees.filter(is_active=True, status='PENDING').exists()
        if stage.decision_rule in {'ANY', 'LEAD_ONE'} or not remaining:
            stage.status = 'RETURNED'
            stage.save(update_fields=['status', 'updated_at'])
            if stage.decision_rule in {'ANY', 'LEAD_ONE'}:
                stage.assignees.filter(is_active=True, status='PENDING').update(status='CANCELLED', is_active=False)
        ApprovalRouteEvent.objects.create(instance=instance, stage=stage, event='RETURN', actor=user, comment=comment)
        _finish_or_advance(instance, user)
        return instance
    pending = stage.assignees.filter(is_active=True, status='PENDING')
    if stage.decision_rule == 'LEAD_ONE':
        if user.pk != stage.lead_user_id:
            # One independent vote satisfies the whole second group.
            redundant = pending.exclude(user_id=stage.lead_user_id)
            for other in redundant.filter(task_id__isnull=False):
                ApprovalNotice.objects.filter(task_id=other.task_id, stage_code=stage.code, intended_user_id=other.user_id,
                    invalidated_at__isnull=True).update(invalidated_at=timezone.now())
                if instance.process in {'GPR', 'SMG'}:
                    from apps.planning.models import WorkTask
                    from apps.planning.task_services import state
                    task = WorkTask.objects.filter(company=instance.company, pk=other.task_id, status='OPEN').first()
                    if task:
                        state(task, 'SUPERSEDED', user, 'Получено решение другого согласующего.')
            redundant.update(status='CANCELLED', is_active=False)
        votes = set(stage.assignees.filter(is_active=True, status='APPROVED').values_list('user_id', flat=True))
        complete = stage.lead_user_id in votes and len(votes) >= 2
    else:
        complete = stage.decision_rule == 'ANY' or not pending.exists()
    if complete:
        stage.status = ('RETURNED' if stage.assignees.filter(is_active=True, status='RETURNED').exists()
            else 'APPROVED')
        stage.save(update_fields=['status', 'updated_at'])
        if stage.decision_rule == 'ANY':
            stage.assignees.filter(is_active=True, status='PENDING').update(status='CANCELLED', is_active=False)
    ApprovalRouteEvent.objects.create(instance=instance, stage=stage, event='DECISION', actor=user, comment=comment,
        details={'approved': True})
    _finish_or_advance(instance, user)
    return instance


def link_task(instance, stage_code, user, task):
    assignment = ApprovalRouteAssignee.objects.select_related('stage__template_stage').filter(
        stage__instance=instance, stage__code=stage_code, user=user, is_active=True).first()
    if not assignment:
        return
    assignment.task_id = task.pk
    assignment.save(update_fields=['task_id', 'updated_at'])
    template = assignment.stage.template_stage
    if template and template.sla_hours and not task.due_date:
        from datetime import timedelta
        task.due_date = timezone.localdate() + timedelta(days=max(1, (template.sla_hours + 23) // 24))
        task.save(update_fields=['due_date', 'updated_at'])


@transaction.atomic
def cancel(document, process, actor, comment=''):
    instance = current_instance(document, process)
    if not instance or instance.status != 'ACTIVE':
        return instance
    instance = ApprovalRouteInstance.objects.select_for_update().get(pk=instance.pk)
    previous_stages = dict(instance.stages.values_list('code', 'status'))
    instance.status = 'CANCELLED'; instance.completed_at = timezone.now()
    instance.save(update_fields=['status', 'completed_at', 'updated_at'])
    instance.stages.filter(status__in=['WAITING', 'PENDING']).update(status='CANCELLED')
    ApprovalRouteEvent.objects.create(instance=instance, event='CANCEL', actor=actor,
        comment=' '.join((comment or '').split()), details={'previous_stages': previous_stages})
    return instance


@transaction.atomic
def reopen(document, process, actor, comment=''):
    instance = current_instance(document, process)
    if not instance or instance.status != 'CANCELLED':
        return instance
    event = instance.events.filter(event='CANCEL').order_by('-pk').first()
    statuses = (event.details or {}).get('previous_stages', {}) if event else {}
    instance.status = 'ACTIVE'; instance.completed_at = None
    instance.save(update_fields=['status', 'completed_at', 'updated_at'])
    for stage in instance.stages.all():
        if stage.code in statuses:
            stage.status = statuses[stage.code]
            stage.save(update_fields=['status', 'updated_at'])
    ApprovalRouteEvent.objects.create(instance=instance, event='START', actor=actor,
        comment=' '.join((comment or '').split()) or 'Согласование восстановлено после отмены.')
    return instance


@transaction.atomic
def reassign(instance, stage_code, old_user, new_user, actor, reason):
    instance = ApprovalRouteInstance.objects.select_for_update().get(pk=instance.pk, company=actor.company)
    if actor.pk != instance.initiated_by_id and 'ADMIN' not in role_codes(actor):
        raise PermissionDenied('Изменить маршрут может инициатор согласования или администратор.')
    stage = ApprovalRouteInstanceStage.objects.select_for_update().select_related('template_stage').get(
        instance=instance, code=stage_code)
    if instance.status != 'ACTIVE' or stage.status not in {'WAITING', 'PENDING'}:
        raise ValidationError('Согласующего можно заменить только в незавершённом этапе.')
    reason = ' '.join((reason or '').split())
    if not reason:
        raise ValidationError('Укажите причину переназначения.')
    current = stage.assignees.select_for_update().filter(user=old_user, is_active=True, status='PENDING').first()
    if not current:
        raise ValidationError('Прежний согласующий уже не ожидает решения.')
    pool_ids = set(next((row['pool'] for row in instance.snapshot.get('stages', []) if row['code'] == stage_code), []))
    if new_user.pk not in pool_ids or new_user.company_id != instance.company_id or not new_user.is_active or new_user.archived_at:
        raise ValidationError('Нового согласующего можно выбрать только из зафиксированного пула этапа.')
    replacing_lead = stage.decision_rule == 'LEAD_ONE' and stage.lead_user_id == old_user.pk
    replacement = stage.assignees.filter(user=new_user, is_active=True).first()
    if replacement:
        if not replacing_lead or replacement.status != 'PENDING' or old_user.pk == new_user.pk:
            raise ValidationError('Этот сотрудник уже назначен на этап.')
        if not stage.assignees.filter(is_active=True).exclude(user_id__in=[old_user.pk, new_user.pk]).exists():
            raise ValidationError('После замены нужен ещё один согласующий.')
    if replacing_lead:
        stage.lead_user = new_user
        stage.save(update_fields=['lead_user', 'updated_at'])
    current.status = 'CANCELLED'; current.is_active = False
    current.save(update_fields=['status', 'is_active', 'updated_at'])
    if current.task_id:
        from apps.planning.models import WorkTask
        from apps.planning.task_services import state
        old_task = WorkTask.objects.filter(pk=current.task_id, company=instance.company, status='OPEN').first()
        if old_task and instance.process in {'GPR', 'SMG'}:
            state(old_task, 'SUPERSEDED', actor, reason)
        ApprovalNotice.objects.filter(task_id=current.task_id, intended_user=old_user,
            invalidated_at__isnull=True).update(invalidated_at=timezone.now())
    if not replacement:
        replacement = ApprovalRouteAssignee.objects.create(stage=stage, user=new_user)
    ApprovalRouteEvent.objects.create(instance=instance, stage=stage, event='REASSIGN', actor=actor,
        previous_user=old_user, new_user=new_user, comment=reason)
    _sync_reassignment(instance, stage, replacement)
    replacement.refresh_from_db(fields=['task_id'])
    return replacement


def _sync_reassignment(instance, stage, replacement):
    """Apply a document-local replacement to the legacy workflow and its tasks."""
    if instance.process == 'MOVEMENT':
        from apps.personnel.models import MovementReviewRequest
        from apps.personnel.departure_workflow import route_for, sync_approval_task
        row = MovementReviewRequest.objects.filter(company=instance.company, pk=instance.document_id).first()
        if not row:
            return
        route = route_for(row)
        route.setdefault(stage.code, {})['assignees'] = list(stage.assignees.filter(
            is_active=True, status='PENDING').values_list('user_id', flat=True))
        row.approval_route = route
        row.save(update_fields=['approval_route', 'updated_at'])
        task = sync_approval_task(row)
        if task:
            link_task(instance, stage.code, replacement.user, task)
        return
    if instance.process == 'RECRUITMENT':
        from apps.personnel.models import RecruitmentRequest
        from apps.personnel.recruitment_request_workflow import _sync_task
        row = RecruitmentRequest.objects.filter(company=instance.company, pk=instance.document_id).first()
        if row:
            task = _sync_task(row)
            if task:
                link_task(instance, stage.code, replacement.user, task)
        return
    if instance.process == 'GPR':
        from apps.planning.models import GlobalPlanVersion
        from apps.planning.task_services import sync_version
        document = GlobalPlanVersion.objects.filter(company=instance.company, pk=instance.document_id).first()
        if document:
            sync_version(document)
        return
    if instance.process == 'SMG':
        from apps.planning.models import DailySchedule
        from apps.planning.daily_schedule_approval import sync
        document = DailySchedule.objects.filter(company=instance.company, pk=instance.document_id).first()
        if document:
            sync(document)


def can_change_route(user, instance):
    return bool(user.is_authenticated and user.company_id == instance.company_id and
        (user.pk == instance.initiated_by_id or 'ADMIN' in role_codes(user)) and instance.status == 'ACTIVE')


def route_block(document, process, user=None):
    instance = current_instance(document, process)
    if not instance:
        return None
    stages = list(instance.stages.all())
    from .approval_reminders import form_context
    return {'instance': instance, 'stages': stages,
        **(form_context(document, instance, user) if user else {}),
        'current': next((stage for stage in stages if stage.status == 'PENDING'), None),
        'can_change': bool(user and can_change_route(user, instance))}
