"""Authoritative catalogue of system task templates and their recipients."""
from collections import defaultdict

from django.db.models import Count

from core.permissions import (
    ASSIGNABLE_ROLES, ESTIMATOR_ROLES, FACT_ROLES, ROLES,
)
from apps.accounts.approval_assignments import (
    PLAN_PROCESSES, PROCESS_STAGES, accepted_roles, eligible_users,
)
from apps.accounts.models import (
    ApprovalAssignment, ApprovalRouteAssignee, Role,
)

from apps.accounts.approval_routes import active_templates

from .models import WorkTask


SYSTEM_TEMPLATES = (
    {
        'code': 'TRAINING', 'kind': 'TRAINING', 'name': 'Учебная копия',
        'source': 'Обучение сотрудников',
        'trigger': 'Администратор назначает учебную копию выбранным участникам.',
        'recipient_rule': 'Получателя выбирают из активных пользователей портала.',
        'roles': ASSIGNABLE_ROLES - {'OBSERVER'}, 'due_rule': 'Задаётся учебной программой.',
    },
    {
        'code': 'CATALOGUE_PERSONNEL', 'kind': 'CATALOGUE', 'name': 'Проверка справочника сотрудников',
        'source': 'Справочники персонала',
        'trigger': 'Создаётся при появлении новой или изменённой записи, требующей проверки.',
        'recipient_rule': 'Активные ответственные за справочник сотрудников.',
        'roles': {'PERSONNEL_CATALOG_MANAGER'}, 'due_rule': 'Определяется заявкой справочника.',
    },
    {
        'code': 'CATALOGUE_EQUIPMENT', 'kind': 'CATALOGUE', 'name': 'Проверка справочника техники',
        'source': 'Справочники техники',
        'trigger': 'Создаётся при появлении новой или изменённой единицы техники.',
        'recipient_rule': 'Активные ответственные за справочник техники.',
        'roles': {'EQUIPMENT_CATALOG_MANAGER', 'MECHANIZATION_DISPATCHER'},
        'due_rule': 'Определяется заявкой справочника.',
    },
    {
        'code': 'RESOURCES', 'kind': 'RESOURCES', 'name': 'Подготовка ресурсов плана',
        'source': 'Формирование ГПР и СМГ',
        'trigger': 'Создаётся после передачи раздела плана профильной службе.',
        'recipient_rule': 'Конкретный участник, назначенный в матрице формирования плана.',
        'roles': {'MANAGER', 'SITE_CHIEF', 'PRODUCTION_HEAD', 'HR_HEAD', 'TECH_HEAD', 'SBO_HEAD', 'RMM_SERVICE'},
        'due_rule': 'До запуска согласования плана.',
    },
    {
        'code': 'SUBMISSION', 'kind': 'SUBMISSION', 'name': 'Следующий этап плана',
        'source': 'ГПР и СМГ',
        'trigger': 'Создаётся после завершения предыдущего этапа подготовки или проверки.',
        'recipient_rule': 'Ответственный планировщик, руководитель проекта или начальник участка.',
        'roles': {'PLANNER', 'MANAGER', 'SITE_CHIEF'}, 'due_rule': 'Определяется этапом плана.',
    },
    {
        'code': 'ESTIMATE', 'kind': 'ESTIMATE', 'name': 'Проверка сметчиком',
        'source': 'Проверка цен ГПР и СМГ',
        'trigger': 'Создаётся при передаче плана на проверку цен.',
        'recipient_rule': 'Назначенный сметчик; руководитель сметчиков может выполнить или переназначить задание.',
        'roles': set(ESTIMATOR_ROLES), 'due_rule': 'Срок проверки, заданный процессом.',
    },
    {
        'code': 'REMARK', 'kind': 'REMARK', 'name': 'Исправление замечания',
        'source': 'Проверка сметчиком',
        'trigger': 'Сметчик создаёт замечание к плану или работе.',
        'recipient_rule': 'Автор проверки выбирает исполнителя из планировщиков или администраторов.',
        'roles': {'ADMIN', 'PLANNER'}, 'due_rule': 'Указывает автор замечания.',
    },
    {
        'code': 'FACT', 'kind': 'FACT', 'name': 'Внесение факта за день',
        'source': 'Производство, персонал, техника и ГСМ',
        'trigger': 'Создаётся автоматически по доступным объектам и рабочему дню.',
        'recipient_rule': 'Диспетчеры и ответственные за соответствующее направление факта.',
        'roles': set(FACT_ROLES), 'due_rule': 'Как правило, следующий рабочий день.',
    },
    {
        'code': 'CARRYOVER', 'kind': 'CARRYOVER', 'name': 'Уточнение остатков',
        'source': 'Корректировка ГПР и СМГ',
        'trigger': 'Создаётся при переносе незавершённых объёмов или изменении закрытого факта.',
        'recipient_rule': 'Ответственный планировщик выбранного объекта.',
        'roles': {'PLANNER'}, 'due_rule': 'Определяется периодом корректировки.',
    },
    {
        'code': 'MANUAL', 'kind': 'MANUAL', 'name': 'Ручное задание',
        'source': 'Раздел «Задания»',
        'trigger': 'Создаётся сотрудником вручную.',
        'recipient_rule': 'Автор выбирает одного активного сотрудника с рабочей ролью.',
        'roles': set(ROLES) - {'OBSERVER'}, 'due_rule': 'Указывает автор задания.',
    },
)


def _people(company, codes):
    if not codes:
        return []
    return list(eligible_users(company, codes, include_admin=False))


def _role_rows(codes, roles):
    return [roles[code] for code in sorted(codes) if code in roles]


def _scope_label(assignment):
    values = [str(value) for value in (assignment.construction_object, assignment.camp) if value]
    return ' · '.join(values) or 'Все объекты и местонахождения'


def catalogue(company):
    """Return system and approval templates with current eligible recipients."""
    roles = {role.code: role for role in Role.objects.all()}
    active_counts = {
        row['kind']: row['count']
        for row in WorkTask.objects.filter(company=company, status__in={'OPEN', 'IN_REVIEW'})
        .values('kind').annotate(count=Count('pk'))
    }
    system = []
    for definition in SYSTEM_TEMPLATES:
        codes = set(definition['roles'])
        recipients = _people(company, codes)
        system.append({**definition, 'role_rows': _role_rows(codes, roles),
            'recipients': recipients[:30], 'recipient_count': len(recipients),
            'remaining_count': max(0, len(recipients) - 30),
            'active_count': active_counts.get(definition['kind'], 0)})

    assignment_rows = list(ApprovalAssignment.objects.filter(
        company=company, is_active=True,
    ).select_related('user__role', 'construction_object', 'camp').order_by(
        'process', 'stage_code', '-is_default', 'construction_object_id', 'camp_id', 'user__last_name', 'user__first_name', 'pk'))
    pools = defaultdict(list)
    for assignment in assignment_rows:
        assignment.scope_label = _scope_label(assignment)
        pools[(assignment.process, assignment.stage_code)].append(assignment)

    approval_active_counts = {
        (row['stage__instance__process'], row['stage__code']): row['count']
        for row in ApprovalRouteAssignee.objects.filter(
            stage__instance__company=company, stage__instance__status='ACTIVE',
            stage__status='PENDING', status='PENDING', is_active=True,
            task_id__isnull=False,
        ).values('stage__instance__process', 'stage__code').annotate(
            count=Count('task_id', distinct=True))
    }

    approval = []
    routes = active_templates(company).prefetch_related(
        'stages__position_groups').order_by('process', 'pk')
    for route in routes:
        processes = PLAN_PROCESSES if route.process in PLAN_PROCESSES else (route.process,)
        definitions = PROCESS_STAGES.get(route.process, ('', {}))[1]
        for stage in route.stages.filter(is_active=True).order_by('position', 'pk'):
            expected = definitions.get(stage.code, ('', ''))[1]
            codes = accepted_roles(route.process, stage.code, expected) if expected else set()
            pool = pools[(route.process, stage.code)]
            fallback = []
            if not pool and route.process in {'GPR', 'SMG'}:
                fallback = _people(company, codes)
            groups = list(stage.position_groups.all())
            conditions = []
            if stage.construction_object_id:
                conditions.append('Объект: ' + str(stage.construction_object))
            if stage.camp_id:
                conditions.append('Местонахождение: ' + str(stage.camp))
            if groups:
                conditions.append('Группы должностей: ' + ', '.join(group.name for group in groups))
            if stage.include_ungrouped:
                conditions.append('Без группы')
            approval.append({
                'code': f'{route.process}:{stage.code}', 'kind': 'APPROVAL',
                'name': stage.name, 'source': 'ГПР / СМГ' if route.process in PLAN_PROCESSES else route.get_process_display(),
                'trigger': f'{stage.get_launch_mode_display()}; порядок {stage.position}.',
                'recipient_rule': ('Выбирается только из настроенного пула этапа.' if pool or route.process in {'MOVEMENT', 'RECRUITMENT'}
                    else 'Если отдельный пул не задан, используются активные сотрудники допустимых ролей.'),
                'role_rows': _role_rows(codes, roles), 'pool': pool,
                'recipients': fallback[:30], 'recipient_count': len(fallback),
                'remaining_count': max(0, len(fallback) - 30),
                'pool_required': route.process in {'MOVEMENT', 'RECRUITMENT'},
                'decision_rule': stage.get_decision_rule_display(),
                'required': stage.is_required, 'conditions': conditions,
                'due_rule': 'Срок связанного задания определяется процессом.',
                'active_count': sum(approval_active_counts.get((process, stage.code), 0) for process in processes),
            })
    return {'system_task_templates': system, 'approval_task_templates': approval}
