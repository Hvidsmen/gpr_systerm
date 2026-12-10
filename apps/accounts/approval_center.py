from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from core.permissions import role_codes
from .approval_assignments import add, assignments, disable
from .approval_routes import can_change_route, ensure_template, reassign
from .models import (
    ApprovalAssignment, ApprovalNotice, ApprovalRouteAssignee, ApprovalRouteInstance,
    ApprovalStageTemplate, User,
)


TABS = [
    ('mine', 'Требуют моего решения'), ('all', 'Все согласования'),
    ('history', 'История'), ('settings', 'Настройки маршрутов'),
    ('tasks', 'Шаблоны заданий'), ('mail', 'Письма'),
]


def _admin(user):
    return 'ADMIN' in role_codes(user)


def _settings_context(user):
    from apps.resources.models import BrigadeGroup
    from apps.projects.models import ConstructionObject
    from apps.personnel.models import Camp
    routes = []
    for process, _ in ApprovalAssignment.PROCESS_CHOICES:
        route = ensure_template(user.company, process, user)
        stages = []
        for stage in route.stages.prefetch_related('position_groups'):
            pool = assignments(user.company, process, stage.code,
                construction_object=stage.construction_object, camp=stage.camp)
            if process == 'MOVEMENT':
                choices = User.objects.filter(company=user.company, is_active=True, archived_at__isnull=True)
            else:
                from .approval_assignments import accepted_roles, eligible_users, stage as stage_definition
                try:
                    expected = stage_definition(process, stage.code)[1]
                    choices = eligible_users(user.company, accepted_roles(process, stage.code, expected), include_admin=True)
                except ValidationError:
                    choices = User.objects.filter(company=user.company, is_active=True, archived_at__isnull=True)
            selected_groups = set(stage.position_groups.values_list('pk', flat=True))
            stages.append({'stage': stage, 'pool': pool, 'choices': choices,
                'group_choices': [{'group': group, 'selected': group.pk in selected_groups}
                    for group in BrigadeGroup.objects.filter(company=user.company)]})
        routes.append({'route': route, 'stages': stages})
    return {'routes': routes, 'position_groups': BrigadeGroup.objects.filter(company=user.company),
        'approval_objects': ConstructionObject.objects.filter(company=user.company).select_related('project'),
        'approval_camps': Camp.objects.filter(company=user.company, is_active=True)}


@transaction.atomic
def _save_stage(request):
    stage = get_object_or_404(ApprovalStageTemplate.objects.select_related('route'), pk=request.POST.get('stage_id'),
        route__company=request.user.company)
    stage.name = request.POST.get('name', '').strip()
    if not stage.name:
        raise ValidationError('Укажите название этапа.')
    try:
        stage.position = int(request.POST.get('position', ''))
    except ValueError:
        raise ValidationError('Укажите порядок этапа целым числом.')
    launch = request.POST.get('launch_mode')
    decision = request.POST.get('decision_rule')
    if launch not in dict(stage.LAUNCH_CHOICES) or decision not in dict(stage.DECISION_CHOICES):
        raise ValidationError('Выберите режим запуска и правило решения.')
    stage.launch_mode = launch
    stage.parallel_group = request.POST.get('parallel_group', '').strip() if launch == 'PARALLEL' else ''
    stage.decision_rule = decision
    stage.is_required = bool(request.POST.get('is_required'))
    stage.is_active = bool(request.POST.get('is_active'))
    stage.include_ungrouped = bool(request.POST.get('include_ungrouped'))
    from apps.projects.models import ConstructionObject
    from apps.personnel.models import Camp
    object_id = request.POST.get('construction_object', '').strip()
    camp_id = request.POST.get('camp', '').strip()
    stage.construction_object = (ConstructionObject.objects.get(pk=object_id, company=request.user.company)
        if object_id else None)
    stage.camp = Camp.objects.get(pk=camp_id, company=request.user.company) if camp_id else None
    stage.save()
    from apps.resources.models import BrigadeGroup
    group_ids = request.POST.getlist('position_groups')
    groups = list(BrigadeGroup.objects.filter(company=request.user.company, pk__in=group_ids))
    if len(groups) != len(set(group_ids)):
        raise ValidationError('Выберите группы должностей своей компании.')
    stage.position_groups.set(groups)
    stage.route.changed_by = request.user
    stage.route.save(update_fields=['changed_by', 'updated_at'])


def _add_pool_member(request):
    stage = get_object_or_404(ApprovalStageTemplate.objects.select_related('route'), pk=request.POST.get('stage_id'),
        route__company=request.user.company)
    user = get_object_or_404(User, pk=request.POST.get('user_id'), company=request.user.company,
        is_active=True, archived_at__isnull=True)
    row = add(company=request.user.company, process=stage.route.process, stage_code=stage.code,
        user=user, actor=request.user, construction_object=stage.construction_object, camp=stage.camp)
    if request.POST.get('is_default'):
        processes = ('GPR', 'SMG') if stage.route.process in {'GPR', 'SMG'} else (stage.route.process,)
        ApprovalAssignment.objects.filter(company=request.user.company, process__in=processes,
            stage_code=stage.code, construction_object=stage.construction_object, camp=stage.camp).update(is_default=False)
        ApprovalAssignment.objects.filter(company=request.user.company, process__in=processes,
            stage_code=stage.code, user=user, construction_object=stage.construction_object, camp=stage.camp).update(is_default=True)
    return row


def _set_default(request):
    row = get_object_or_404(ApprovalAssignment, pk=request.POST.get('assignment_id'), company=request.user.company,
        is_active=True)
    processes = ('GPR', 'SMG') if row.process in {'GPR', 'SMG'} else (row.process,)
    scope = ApprovalAssignment.objects.filter(company=request.user.company, process__in=processes,
        stage_code=row.stage_code, construction_object=row.construction_object, camp=row.camp, is_active=True)
    scope.update(is_default=False)
    scope.filter(user=row.user).update(is_default=True)


def _reassign(request):
    instance = get_object_or_404(ApprovalRouteInstance, pk=request.POST.get('instance_id'), company=request.user.company)
    if not can_change_route(request.user, instance):
        raise PermissionDenied('Изменить маршрут может инициатор или администратор.')
    old_user = get_object_or_404(User, pk=request.POST.get('old_user_id'), company=request.user.company)
    new_user = get_object_or_404(User, pk=request.POST.get('new_user_id'), company=request.user.company)
    replacement = reassign(instance, request.POST.get('stage_code', ''), old_user, new_user,
        request.user, request.POST.get('reason', ''))
    if not replacement.task_id and replacement.stage.status == 'PENDING':
        from apps.planning.models import WorkTask
        from apps.planning.task_services import ensure
        stage = replacement.stage
        task = ensure(instance.company, f'unified-approval:{instance.pk}:{stage.pk}:{replacement.pk}', kind='APPROVAL',
            title=f'Согласовать: {instance.document_label}', description=f'Этап: {stage.name}',
            assigned_to=new_user, created_by=instance.initiated_by)
        replacement.task_id = task.pk
        replacement.save(update_fields=['task_id', 'updated_at'])
        from .approval_mail import queue_task
        queue_task(task, instance.process, stage.code, new_user)
    return replacement


@login_required
def center(request):
    if not request.user.company_id:
        raise PermissionDenied('Пользователю не назначена компания.')
    tab = request.GET.get('tab', 'mine')
    if tab not in dict(TABS):
        tab = 'mine'
    if tab in {'settings', 'mail'} and not _admin(request.user):
        tab = 'mine'
    if request.method == 'POST':
        action = request.POST.get('action')
        try:
            if action in {'save_stage', 'add_pool', 'remove_pool', 'set_default'} and not _admin(request.user):
                raise PermissionDenied('Настройки маршрутов доступны только администратору.')
            if action == 'save_stage':
                _save_stage(request); messages.success(request, 'Настройки этапа сохранены. Запущенные маршруты не изменены.')
            elif action == 'add_pool':
                _add_pool_member(request); messages.success(request, 'Сотрудник добавлен в пул этапа.')
            elif action == 'remove_pool':
                disable(company=request.user.company, assignment_id=request.POST.get('assignment_id'),
                    actor=request.user, reason=request.POST.get('reason', ''))
                messages.success(request, 'Сотрудник удалён из пула. История сохранена.')
            elif action == 'set_default':
                _set_default(request); messages.success(request, 'Согласующий по умолчанию изменён.')
            elif action == 'reassign':
                replacement = _reassign(request)
                text = ('Согласующий заменён. Старое задание и ссылка отменены, новое письмо поставлено в отправку.'
                    if replacement.task_id else
                    'Согласующий заменён. Новое задание и письмо будут созданы при запуске этого этапа.')
                messages.success(request, text)
            else:
                raise ValidationError('Неизвестное действие.')
        except ValidationError as exc:
            messages.error(request, '; '.join(exc.messages))
        return redirect(request.path + '?tab=' + ('settings' if action in {'save_stage','add_pool','remove_pool','set_default'} else tab))

    instances = ApprovalRouteInstance.objects.filter(company=request.user.company).select_related(
        'initiated_by', 'template').prefetch_related('stages__assignees__user', 'events__actor')
    if tab == 'mine':
        instances = instances.filter(status='ACTIVE', stages__status='PENDING',
            stages__assignees__user=request.user, stages__assignees__is_active=True,
            stages__assignees__status='PENDING').distinct()
    elif tab == 'history':
        instances = instances.exclude(status='ACTIVE')
        if not _admin(request.user):
            instances = instances.filter(Q(initiated_by=request.user) | Q(stages__assignees__user=request.user)).distinct()
    elif tab == 'all' and not _admin(request.user) and role_codes(request.user).isdisjoint({'CEO', 'OBSERVER'}):
        instances = instances.filter(Q(initiated_by=request.user) | Q(stages__assignees__user=request.user)).distinct()
    context = {'tabs': TABS, 'active_tab': tab, 'instances': instances[:300], 'is_approval_admin': _admin(request.user)}
    if tab == 'settings':
        context.update(_settings_context(request.user))
    if tab == 'mail':
        from apps.planning.models import TaskEmailNotice
        context['approval_notices'] = ApprovalNotice.objects.filter(company=request.user.company).select_related('intended_user')[:300]
        context['task_notices'] = TaskEmailNotice.objects.filter(company=request.user.company).select_related('intended_user','task')[:300]
    if tab == 'tasks':
        from apps.planning.task_templates import catalogue
        context.update(catalogue(request.user.company))
    if tab in {'mine', 'all'}:
        from apps.planning.models import WorkTask
        represented = ApprovalRouteAssignee.objects.filter(stage__instance__company=request.user.company,
            task_id__isnull=False).values_list('task_id', flat=True)
        legacy = WorkTask.objects.filter(company=request.user.company, kind='APPROVAL', status='OPEN').exclude(pk__in=represented)
        if tab == 'mine':
            legacy = legacy.filter(Q(assigned_to=request.user) | Q(assigned_to__isnull=True, target_role__in=role_codes(request.user)))
        context['legacy_tasks'] = legacy.select_related('assigned_to','created_by')[:200]
    return render(request, 'accounts/approval_center.html', context)


@login_required
def detail(request, pk):
    instance = get_object_or_404(ApprovalRouteInstance.objects.select_related('initiated_by').prefetch_related(
        'stages__assignees__user', 'events__actor', 'events__previous_user', 'events__new_user'),
        pk=pk, company=request.user.company)
    users = {user.pk: user for user in User.objects.filter(company=request.user.company,
        is_active=True, archived_at__isnull=True)}
    snapshot = {row['code']: row for row in instance.snapshot.get('stages', [])}
    stages = list(instance.stages.all())
    for stage in stages:
        stage.pool_users = [users[pk] for pk in snapshot.get(stage.code, {}).get('pool', []) if pk in users]
    return render(request, 'accounts/approval_detail.html', {'instance': instance, 'stages': stages,
        'can_change': can_change_route(request.user, instance)})
