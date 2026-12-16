import re
from textwrap import wrap
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from core.permissions import role_codes
from .approval_assignments import add, assignments, disable
from .approval_routes import active_templates, can_change_route, ensure_template, reassign, settings_process
from .approval_graphs import (
    ENTRY_EVENTS, draft_revision, publish as publish_graph_revision, published_revision,
    validate_revision,
)
from .models import (
    ApprovalAssignment, ApprovalGraphEdge, ApprovalGraphNode, ApprovalNotice,
    ApprovalRouteAssignee, ApprovalRouteGraphRevision, ApprovalRouteInstance,
    ApprovalStageTemplate, User,
)


TABS = [
    ('mine', 'Требуют моего решения'), ('all', 'Все согласования'),
    ('history', 'История'), ('settings', 'Настройки маршрутов'),
    ('formation', 'Матрица ГПР/СМГ'), ('passes', 'Матрица пропусков'),
    ('tasks', 'Шаблоны заданий'), ('mail', 'Письма'),
]


def _admin(user):
    return 'ADMIN' in role_codes(user)


def _describe_graph(nodes, edges, objects, camps):
    labels = {
        'MOVEMENT_KIND': ENTRY_EVENTS,
        'CONSTRUCTION_OBJECT': {str(obj.pk): obj.name for obj in objects},
        'CAMP': {str(camp.pk): camp.name for camp in camps},
    }
    by_id = {node.pk: node for node in nodes}
    for node in nodes:
        node.outgoing = []
        node.incoming = []
        node.caption = node.stage.name if node.stage_id else node.name
        node.conditions = []
        if node.settings:
            stage = node.settings['stage']
            if stage.construction_object_id:
                node.conditions.append(f'Объект — {stage.construction_object.name}')
            if stage.camp_id:
                node.conditions.append(f'Место — {stage.camp.name}')
            groups = [group.name for group in stage.position_groups.all()]
            if stage.include_ungrouped:
                groups.append('без группы' if groups else 'Без группы')
            if groups:
                node.conditions.append(' или '.join(groups))
            people = {a.user_id: a.user.full_name for a in node.settings['pool']}
            node.people = [people[pk] for pk in sorted(people, key=lambda pk: pk != stage.lead_user_id)]
    for edge in edges:
        source, target = by_id[edge.source_id], by_id[edge.target_id]
        source.outgoing.append(edge)
        target.incoming.append(edge)
        edge.source, edge.target = source, target
        condition = edge.condition or {}
        field = condition.get('field', 'ALWAYS')
        value = condition.get('value', '')
        values = value if isinstance(value, list) else [value]
        edge.choice = f'{field}:{value}'
        edge.keep_condition = field != 'ALWAYS' and str(value) not in labels.get(field, {})
        conditions = []
        if edge.is_else:
            conditions.append('Иначе')
        elif field != 'ALWAYS':
            conditions.append(' или '.join(labels.get(field, {}).get(str(v), str(v)) for v in values))
        conditions.extend(target.conditions)
        edge.rule = ' и '.join(f'({part})' if len(conditions) > 1 and ' или ' in part else part
                               for part in conditions) or 'Всегда'
        edge.caption = ' · '.join(filter(None, [edge.rule if conditions else '', edge.condition_label]))
    _layout_transitions(nodes, edges)


def _layout_transitions(nodes, edges):
    # Reserve one shared strip per column of branches, without changing saved coordinates.
    cuts = []
    for edge in edges:
        left, right = sorted((edge.source.x, edge.target.x))
        if edge.caption and 212 <= right - left < 460 and not any(left < x < right for x in cuts):
            cuts.append((left + right) // 2)
    for node in nodes:
        node.display_x = node.x + 236 * sum(x <= node.x for x in cuts)
    for edge in edges:
        source, target = edge.source, edge.target
        x1, x2 = source.display_x, target.display_x
        direction = 1 if x2 >= x1 else -1
        start, end = x1 + direction * 106, x2 - direction * 110
        if abs(x2 - x1) < 220:
            # Vertically stacked nodes in a manually arranged draft.
            side = max(x1, x2) + 230
            edge.path = f'M{x1 + 106} {source.y} H{side} V{target.y} H{x2 + 110}'
            edge.label_x, edge.label_y = side, (source.y + target.y) // 2
        else:
            merge = len(target.incoming) > 1 and len(source.outgoing) == 1
            turn = end - direction * 16 if merge else start + direction * 16
            edge.path = f'M{start} {source.y} H{turn} V{target.y} H{end}'
            edge.label_x = (start + turn if merge else turn + end) // 2
            edge.label_y = source.y if merge else target.y
        lines = wrap(edge.caption, width=26, max_lines=4, placeholder='…')
        edge.lines = [(line, 4 + 15 * i - (len(lines) - 1) * 15 // 2) for i, line in enumerate(lines)]
        edge.height = 15 * len(lines) + 12
        edge.top = -(edge.height // 2)


def _settings_context(user, view='table', selected_process=None):
    from apps.resources.models import BrigadeGroup
    from apps.projects.models import ConstructionObject
    from apps.personnel.models import Camp
    from .approval_availability import timesheet_day
    from .one_c_timesheets import attendance_state
    attendance_day = timesheet_day()
    attendance = attendance_state(user.company, attendance_day)
    selected_process = settings_process(selected_process)
    process_options = [(code, 'ГПР / СМГ' if code == 'GPR' else label)
                       for code, label in ApprovalAssignment.PROCESS_CHOICES if code != 'SMG']
    process_codes = {code for code, _ in process_options}
    if selected_process not in process_codes:
        selected_process = process_options[0][0]
    objects = ConstructionObject.objects.filter(company=user.company).select_related('project')
    camps = Camp.objects.filter(company=user.company, is_active=True)
    routes = []
    for process, label in process_options:
        route = ensure_template(user.company, process, user)
        if process != selected_process:
            continue
        process = route.process
        published = published_revision(route, user)
        draft = route.graph_revisions.filter(status='DRAFT').first()
        graph = draft or published
        stages = []
        pools = {}
        if view == 'graph':
            # A graph covers all document scopes, including object-specific pools.
            for member in ApprovalAssignment.objects.filter(company=user.company, process=process,
                    is_active=True, user__company=user.company).select_related(
                    'user__role', 'construction_object', 'camp').order_by('-is_default', 'pk'):
                pools.setdefault(member.stage_code, []).append(member)
        for stage in route.stages.select_related('construction_object', 'camp').prefetch_related('position_groups'):
            pool = pools.get(stage.code, []) if view == 'graph' else assignments(
                user.company, process, stage.code, construction_object=stage.construction_object, camp=stage.camp)
            for assignment in pool:
                assignment.timesheet_linked = bool(assignment.user.timesheet_employee_id)
                assignment.was_present = assignment.user.timesheet_employee_id in attendance['present']
                assignment.was_recorded = assignment.user.timesheet_employee_id in attendance['recorded']
            if process == 'MOVEMENT':
                choices = User.objects.filter(company=user.company, is_active=True, archived_at__isnull=True)
            else:
                from .approval_assignments import accepted_roles, eligible_users, stage as stage_definition
                try:
                    expected = stage_definition(process, stage.code)[1]
                    choices = eligible_users(user.company, accepted_roles(process, stage.code, expected), include_admin=True)
                except ValidationError:
                    choices = User.objects.filter(company=user.company, is_active=True, archived_at__isnull=True)
            selected_groups = {group.pk for group in stage.position_groups.all()}
            choices = choices.select_related('role')
            stages.append({'stage': stage, 'pool': pool, 'choices': choices,
                'lead_choices': list({a.user_id: a.user for a in pool}.values()),
                'group_choices': [{'group': group, 'selected': group.pk in selected_groups}
                    for group in BrigadeGroup.objects.filter(company=user.company)]})
        graph_nodes = list(graph.nodes.select_related('stage').order_by('x', 'y', 'pk'))
        stage_settings = {row['stage'].pk: row for row in stages}
        for node in graph_nodes:
            node.settings = stage_settings.get(node.stage_id)
        graph_edges = list(graph.edges.select_related('source', 'target'))
        if view == 'graph':
            _describe_graph(graph_nodes, graph_edges, objects, camps)
        routes.append({'route': route, 'label': label, 'stages': stages, 'graph': graph,
            'published_graph': published, 'draft_graph': draft, 'graph_nodes': graph_nodes,
            'graph_edges': graph_edges, 'graph_errors': validate_revision(graph)})
    return {'routes': routes, 'position_groups': BrigadeGroup.objects.filter(company=user.company),
        'approval_objects': objects,
        'approval_camps': camps,
        'approval_attendance_day': attendance_day,
        'approval_attendance_loaded': attendance['loaded'],
        'approval_attendance_run': attendance['run'],
        'settings_view': view, 'settings_process': selected_process,
        'settings_process_options': process_options,
        'graph_node_types': ApprovalGraphNode.TYPE_CHOICES}


@transaction.atomic
def _save_stage(request):
    stage = get_object_or_404(ApprovalStageTemplate.objects.select_related('route'), pk=request.POST.get('stage_id'),
        route__in=active_templates(request.user.company))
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
    stage.lead_user = None
    if decision == 'LEAD_ONE':
        lead = request.POST.get('lead_user', '')
        members = ApprovalAssignment.objects.filter(company=request.user.company, process=stage.route.process,
            stage_code=stage.code, is_active=True, user__company=request.user.company,
            user__is_active=True, user__archived_at__isnull=True)
        ids = set(members.values_list('user_id', flat=True))
        if lead not in {str(pk) for pk in ids}:
            raise ValidationError('Выберите обязательного согласующего из пула этапа.')
        if len(ids) < 2:
            raise ValidationError('Добавьте в пул ещё одного согласующего.')
        stage.lead_user_id = int(lead)
    stage.is_required = bool(request.POST.get('is_required'))
    stage.is_active = bool(request.POST.get('is_active'))
    stage.include_ungrouped = bool(request.POST.get('include_ungrouped'))
    sla = request.POST.get('sla_hours', '').strip()
    if sla and (not sla.isdigit() or int(sla) < 1):
        raise ValidationError('Срок этапа должен быть целым числом часов больше нуля.')
    stage.sla_hours = int(sla) if sla else None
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


def _graph_revision(request, *, draft=True):
    query = ApprovalRouteGraphRevision.objects.select_related('route').filter(
        pk=request.POST.get('revision_id'), route__in=active_templates(request.user.company))
    if draft:
        query = query.filter(status='DRAFT')
    return get_object_or_404(query)


@transaction.atomic
def _graph_action(request, action):
    if action == 'create_graph_draft':
        route = get_object_or_404(active_templates(request.user.company),
            pk=request.POST.get('route_id'), is_active=True)
        draft_revision(route, request.user)
        return 'Создан черновик новой версии маршрута.'
    revision = _graph_revision(request)
    if action == 'discard_graph_draft':
        revision.delete()
        return 'Черновик удалён. Опубликованная версия не изменена.'
    if action == 'add_graph_node':
        node_type = request.POST.get('node_type')
        if node_type not in dict(ApprovalGraphNode.TYPE_CHOICES):
            raise ValidationError('Выберите тип узла.')
        name = request.POST.get('name', '').strip() or dict(ApprovalGraphNode.TYPE_CHOICES)[node_type]
        stage = None
        if node_type == 'STAGE':
            stage_id = request.POST.get('stage_id')
            if stage_id:
                stage = get_object_or_404(ApprovalStageTemplate, pk=stage_id, route=revision.route)
            else:
                code = 'CUSTOM_' + uuid4().hex[:12].upper()
                position = (revision.route.stages.order_by('-position').values_list('position', flat=True).first() or 0) + 10
                stage = ApprovalStageTemplate.objects.create(route=revision.route, code=code, name=name,
                    position=position, is_required=True)
        config = {}
        if node_type == 'ENTRY':
            event = request.POST.get('entry_event', 'DEFAULT')
            if event not in {'DEFAULT', 'ARRIVAL', 'DEPARTURE', 'TRANSFER'}:
                raise ValidationError('Выберите допустимую точку входа.')
            config['event'] = event
        max_x = revision.nodes.order_by('-x').values_list('x', flat=True).first() or 0
        ApprovalGraphNode.objects.create(revision=revision, key=f'{node_type}_{uuid4().hex[:12]}',
            node_type=node_type, name=name, stage=stage, x=max_x + 220, y=80, config=config)
        return 'Узел добавлен в черновик.'
    if action == 'save_graph_node':
        node = get_object_or_404(ApprovalGraphNode, pk=request.POST.get('node_id'), revision=revision)
        node.name = node.stage.name if node.stage_id else (request.POST.get('name', '').strip() or node.name)
        try:
            node.x = int(request.POST.get('x', node.x)); node.y = int(request.POST.get('y', node.y))
        except ValueError:
            raise ValidationError('Координаты узла должны быть целыми числами.')
        node.save(update_fields=['name', 'x', 'y', 'updated_at'])
        return 'Узел сохранён.'
    if action == 'delete_graph_node':
        node = get_object_or_404(ApprovalGraphNode, pk=request.POST.get('node_id'), revision=revision)
        node.delete()
        return 'Узел и связанные переходы удалены из черновика.'
    if action in {'add_graph_edge', 'save_graph_edge'}:
        source = get_object_or_404(ApprovalGraphNode, pk=request.POST.get('source_id'), revision=revision)
        target = get_object_or_404(ApprovalGraphNode, pk=request.POST.get('target_id'), revision=revision)
        if source.pk == target.pk:
            raise ValidationError('Нельзя соединить узел с самим собой.')
        edge = (get_object_or_404(ApprovalGraphEdge, pk=request.POST.get('edge_id'), revision=revision,
            source=source) if action == 'save_graph_edge' else ApprovalGraphEdge(revision=revision, source=source))
        if revision.edges.filter(source=source, target=target).exclude(pk=edge.pk).exists():
            raise ValidationError('Такой переход уже существует.')
        choice = request.POST.get('condition_choice', 'ALWAYS:')
        field, _, value = choice.partition(':')
        if field == 'KEEP' and action == 'save_graph_edge':
            condition = edge.condition
        elif field == 'ALWAYS':
            condition = {}
        elif field in {'MOVEMENT_KIND', 'CONSTRUCTION_OBJECT', 'CAMP'}:
            condition = {'field': field, 'value': value}
        else:
            raise ValidationError('Выберите условие из справочника.')
        if field == 'MOVEMENT_KIND' and value not in {'ARRIVAL', 'DEPARTURE', 'TRANSFER'}:
            raise ValidationError('Выберите допустимый тип заявки.')
        if field == 'CONSTRUCTION_OBJECT':
            from apps.projects.models import ConstructionObject
            if not ConstructionObject.objects.filter(pk=value, company=request.user.company).exists():
                raise ValidationError('Выберите строительный объект своей компании.')
        if field == 'CAMP':
            from apps.personnel.models import Camp
            if not Camp.objects.filter(pk=value, company=request.user.company).exists():
                raise ValidationError('Выберите местонахождение своей компании.')
        edge.target = target
        edge.is_else = bool(request.POST.get('is_else'))
        edge.condition = {} if edge.is_else else condition
        edge.condition_label = request.POST.get('condition_label', '').strip()
        edge.full_clean()
        edge.save()
        return 'Переход сохранён.'
    if action == 'delete_graph_edge':
        get_object_or_404(ApprovalGraphEdge, pk=request.POST.get('edge_id'), revision=revision).delete()
        return 'Переход удалён из черновика.'
    if action == 'publish_graph':
        publish_graph_revision(revision, request.user)
        return 'Новая версия маршрута опубликована. Запущенные согласования не изменены.'
    raise ValidationError('Неизвестное действие с графом.')


def _add_pool_member(request):
    stage = get_object_or_404(ApprovalStageTemplate.objects.select_related('route'), pk=request.POST.get('stage_id'),
        route__in=active_templates(request.user.company))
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
        from .approval_routes import link_task
        link_task(instance, stage.code, new_user, task)
        replacement.refresh_from_db(fields=['task_id'])
        from .approval_mail import queue_task
        queue_task(task, instance.process, stage.code, new_user)
    return replacement


@login_required
def center(request):
    if not request.user.company_id:
        raise PermissionDenied('Пользователю не назначена компания.')
    tab = request.GET.get('tab', 'mine')
    if tab == 'passes':
        if not _admin(request.user):
            raise PermissionDenied
        from .pass_matrix import PassMatrixForm
        form = PassMatrixForm(request.user, request.POST if request.method == 'POST' else None)
        if form.is_valid():
            form.save()
            messages.success(request, 'Матрица пропусков сохранена.')
            return redirect(request.path + '?tab=passes')
        return render(request, 'accounts/approval_center.html', {
            'tabs': TABS, 'active_tab': tab, 'is_approval_admin': True, 'pass_form': form,
        })
    if tab not in dict(TABS):
        tab = 'mine'
    if tab in {'settings', 'formation', 'mail'} and not _admin(request.user):
        tab = 'mine'
    if request.method == 'POST':
        action = request.POST.get('action')
        graph_actions = {'create_graph_draft', 'discard_graph_draft', 'add_graph_node', 'save_graph_node',
            'delete_graph_node', 'add_graph_edge', 'save_graph_edge', 'delete_graph_edge', 'publish_graph'}
        try:
            if action in {'save_stage', 'add_pool', 'remove_pool', 'set_default'} | graph_actions and not _admin(request.user):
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
            elif action in graph_actions:
                messages.success(request, _graph_action(request, action))
            else:
                raise ValidationError('Неизвестное действие.')
        except ValidationError as exc:
            messages.error(request, '; '.join(exc.messages))
        settings_actions = {'save_stage','add_pool','remove_pool','set_default'} | graph_actions
        params = {'tab': 'settings' if action in settings_actions else tab}
        if action in graph_actions or request.POST.get('return_view') == 'graph':
            params['view'] = 'graph'
        process = request.GET.get('process')
        if process in dict(ApprovalAssignment.PROCESS_CHOICES):
            params['process'] = settings_process(process) if action in settings_actions else process
        anchor = request.POST.get('return_anchor', '')
        if not re.fullmatch(r'graph-(?:node|route)-\d+', anchor):
            anchor = ''
        return redirect(request.path + '?' + urlencode(params) + ('#' + anchor if anchor else ''))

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
        view = request.GET.get('view', 'table')
        context.update(_settings_context(request.user, 'graph' if view == 'graph' else 'table',
            request.GET.get('process')))
    if tab == 'formation':
        from .approval_views import formation_context
        context.update(formation_context(request.user))
        context['formation_return_to'] = 'center'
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
    privileged = not role_codes(request.user).isdisjoint({'ADMIN', 'CEO', 'OBSERVER'})
    participates = instance.initiated_by_id == request.user.pk or any(
        assignee.user_id == request.user.pk
        for stage in instance.stages.all() for assignee in stage.assignees.all()
    )
    if not privileged and not participates:
        raise PermissionDenied('Это согласование недоступно пользователю.')
    users = {user.pk: user for user in User.objects.filter(company=request.user.company,
        is_active=True, archived_at__isnull=True)}
    snapshot = {row['code']: row for row in instance.snapshot.get('stages', [])}
    stages = list(instance.stages.all())
    for stage in stages:
        stage.pool_users = [users[pk] for pk in snapshot.get(stage.code, {}).get('pool', []) if pk in users]
    stage_by_key = {stage.node_key: stage for stage in stages if stage.node_key}
    graph = instance.snapshot.get('graph') or {}
    graph_nodes = []
    by_key = {}
    for source in graph.get('nodes', []):
        node = dict(source)
        node['stage_obj'] = stage_by_key.get(node.get('key'))
        graph_nodes.append(node); by_key[node.get('key')] = node
    graph_edges = []
    for source in graph.get('edges', []):
        edge = dict(source)
        edge['source_node'] = by_key.get(edge.get('source'))
        edge['target_node'] = by_key.get(edge.get('target'))
        if edge['source_node'] and edge['target_node']:
            graph_edges.append(edge)
    return render(request, 'accounts/approval_detail.html', {'instance': instance, 'stages': stages,
        'can_change': can_change_route(request.user, instance), 'graph_nodes': graph_nodes,
        'graph_edges': graph_edges, 'detail_view': 'graph' if request.GET.get('view') == 'graph' else 'table'})
