"""Company approval-stage owners and audited manual replacement."""
from collections import OrderedDict

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from core.permissions import role_codes
from core.plan_approval import SECTION_ROLES
from .models import ApprovalAssignment, ApprovalAssignmentChange, User


MOVEMENT_STAGES = OrderedDict([
    ('MANAGER', ('Руководитель проекта или начальник участка', 'MANAGER')),
    ('SITE_CHIEF', ('Начальник участка', 'SITE_CHIEF')),
    ('PEREVAKHTA_SPECIALIST', ('Специалист перевахты', 'PEREVAKHTA_SPECIALIST')),
    ('SBO', ('СБО', 'SBO_HEAD')),
    ('RMM', ('РММ', 'RMM_SERVICE')),
    ('MECHANIZATION', ('Механизация', 'MECHANIZATION_DISPATCHER')),
    ('DINING', ('Столовая', 'DINING')),
    ('AHO', ('АХО', 'AHO')),
    ('DUDINKA_HEAD', ('Руководитель ОП Дудинка', 'DUDINKA_HEAD')),
    ('DUDINKA_SECURITY_DEPUTY', ('Заместитель руководителя ОП по безопасности', 'DUDINKA_SECURITY_DEPUTY')),
    ('CHIEF_MECHANIC', ('Главный механик', 'CHIEF_MECHANIC')),
    ('PARAMEDIC', ('Фельдшер', 'PARAMEDIC')),
    ('PERSONNEL_SPECIALIST', ('Специалист по персоналу', 'PERSONNEL_SPECIALIST')),
    ('LABOR_ECONOMIST', ('Эксперт по экономике труда и заработной плате', 'LABOR_ECONOMIST')),
])
PLAN_STAGES = OrderedDict([
    ('PROJECT', ('Руководитель проекта / начальник участка', 'MANAGER')),
    ('PRODUCTION', ('Работы', 'PRODUCTION_HEAD')),
    ('HR', ('Должности', 'HR_HEAD')),
    ('TECH', ('Техника и ГСМ', 'TECH_HEAD')),
    ('RMM', ('Служба РММ', 'RMM_SERVICE')),
    ('SECURITY', ('Служба безопасности', 'SECURITY_HEAD')),
    ('SBO', ('Служба СБО', 'SBO_HEAD')),
    ('CEO', ('Финальное утверждение', 'CEO')),
])
RECRUITMENT_STAGES = OrderedDict([
    ('PROJECT', ('Руководитель проекта / начальник участка', 'MANAGER')),
    ('LABOR', ('Главный эксперт по экономике труда и заработной плате', 'LABOR_ECONOMIST')),
])
PROCESS_STAGES = OrderedDict([
    ('MOVEMENT', ('Заявки на заезд и выезд', MOVEMENT_STAGES)),
    ('RECRUITMENT', ('Заявки на подбор персонала', RECRUITMENT_STAGES)),
    ('GPR', ('ГПР', PLAN_STAGES)),
    ('SMG', ('СМГ', PLAN_STAGES)),
])
PLAN_PROCESSES=('GPR','SMG')


def stage(process, stage_code):
    try:return PROCESS_STAGES[process][1][stage_code]
    except KeyError:raise ValidationError('Неизвестный этап согласования.')


def accepted_roles(process, stage_code, expected_role=None):
    """Roles that may perform one route stage; PROJECT deliberately has two."""
    expected_role = expected_role or stage(process, stage_code)[1]
    if process in {'RECRUITMENT', 'MOVEMENT'} and stage_code == 'MANAGER':
        return {'MANAGER', 'SITE_CHIEF'}
    if process == 'RECRUITMENT' and stage_code == 'PROJECT':
        return {'MANAGER', 'SITE_CHIEF'}
    if process in {'GPR', 'SMG'} and stage_code in SECTION_ROLES:
        return set(SECTION_ROLES[stage_code])
    return {expected_role}


def eligible_users(company,roles,*,include_admin=False):
    """Active company users whose primary or additional access group has a route role."""
    roles=set(roles)
    if include_admin:roles.add('ADMIN')
    query=Q(role__code__in=roles)|Q(access_group__role__code__in=roles)|Q(access_groups__role__code__in=roles)
    if include_admin:query|=Q(is_superuser=True)
    return User.objects.filter(company=company,is_active=True,archived_at__isnull=True).filter(
        query).select_related('role').distinct().order_by('last_name','first_name','username','pk')


def _object_path(company, construction_object):
    """Return the selected object followed by its parents, most specific first."""
    if not construction_object:return []
    from apps.projects.models import ConstructionObject
    current=(construction_object if hasattr(construction_object,'parent_id') else
        ConstructionObject.objects.filter(company=company,pk=construction_object).select_related('parent').first())
    result=[];seen=set()
    while current and current.pk not in seen:
        seen.add(current.pk);result.append(current.pk)
        current=(current.parent if hasattr(current,'parent') else
            ConstructionObject.objects.filter(company=company,pk=current.parent_id).select_related('parent').first()) if current.parent_id else None
    return result


def _resolved(company, process, stage_code, *, construction_object=None, camp=None, **unused):
    """Return the configured pool from the most specific object/location scope."""
    object_path=_object_path(company,construction_object);camp_id=getattr(camp,'pk',camp)
    rows=list(ApprovalAssignment.objects.select_related('user__role','construction_object','camp').filter(
        company=company,process=process,stage_code=stage_code,is_active=True).order_by('pk'))
    ranked=[]
    for row in rows:
        if row.construction_object_id and row.construction_object_id not in object_path:continue
        if row.camp_id and row.camp_id!=camp_id:continue
        if row.camp_id and not camp_id:continue
        if row.construction_object_id:
            object_rank=len(object_path)-object_path.index(row.construction_object_id)
            base=300 if row.camp_id else 200
        else:
            object_rank=0;base=100 if row.camp_id else 0
        ranked.append((base+object_rank,row))
    if not ranked:return [],False
    best=max(rank for rank,_ in ranked)
    return [row for rank,row in ranked if rank==best],True


def assignments(company, process, stage_code, *, construction_object=None, camp=None, **unused):
    """Resolve the complete allowed pool from the most specific scope."""
    return _resolved(company,process,stage_code,construction_object=construction_object,camp=camp)[0]


def assignment(company, process, stage_code, *, construction_object=None, camp=None, **unused):
    """Backwards-compatible first approver for callers that require one user."""
    rows=assignments(company,process,stage_code,construction_object=construction_object,camp=camp)
    return rows[0] if rows else None


def assignees(company, process, stage_code, expected_role=None, *, construction_object=None, camp=None, **unused):
    """Default assignees selected from the configured pool for a new route."""
    expected_role=expected_role or stage(process,stage_code)[1]
    rows,configured=_resolved(company,process,stage_code,construction_object=construction_object,camp=camp)
    allowed=accepted_roles(process,stage_code,expected_role)
    if rows:
        result=[];seen=set()
        for row in ([item for item in rows if item.is_default] or rows):
            if (row.user_id in seen or not row.user.is_active or row.user.company_id!=company.pk or row.user.archived_at is not None
                    or process!='MOVEMENT' and role_codes(row.user).isdisjoint(allowed|{'ADMIN'})):continue
            seen.add(row.user_id);result.append(row.user)
        return result
    if configured:return []
    people=list(eligible_users(company,allowed)[:2])
    return people[:1] if len(people)==1 else []


def assignee(company, process, stage_code, expected_role=None, *, construction_object=None, camp=None, **unused):
    """Backwards-compatible first owner for callers that require one user."""
    people=assignees(company,process,stage_code,expected_role,
        construction_object=construction_object,camp=camp)
    return people[0] if people else None


def authorized(user, process, stage_code, expected_role=None, *, construction_object=None, camp=None,
        selected_user_ids=None, **unused):
    codes=role_codes(user)
    if 'ADMIN' in codes:return True
    if selected_user_ids is not None:
        return user.pk in {int(value) for value in selected_user_ids if str(value).isdigit()}
    expected_role=expected_role or stage(process,stage_code)[1]
    rows,configured=_resolved(user.company,process,stage_code,construction_object=construction_object,camp=camp)
    allowed = accepted_roles(process, stage_code, expected_role)
    if rows:
        selected=any(row.user_id==user.pk and row.user.is_active for row in ([item for item in rows if item.is_default] or rows))
        return selected if process=='MOVEMENT' else selected and not codes.isdisjoint(allowed)
    if configured:return False
    return not codes.isdisjoint(allowed)


def _validate_assignment(*,company,process,stage_code,user,construction_object=None,camp=None):
    label,expected_role=stage(process,stage_code)
    if user.company_id!=company.pk or not user.is_active or user.archived_at is not None:
        raise ValidationError('Выберите активного пользователя своей компании.')
    allowed=accepted_roles(process,stage_code,expected_role)
    if process!='MOVEMENT' and role_codes(user).isdisjoint(allowed|{'ADMIN'}):
        raise ValidationError(f'Для этапа «{label}» нужен пользователь с допустимой ролью или администратор.')
    if construction_object and construction_object.company_id!=company.pk:raise ValidationError('Строительный объект другой компании.')
    if camp and camp.company_id!=company.pk:raise ValidationError('Местонахождение другой компании.')


def _add_one(*,company,process,stage_code,user,actor,construction_object=None,camp=None):
    _validate_assignment(company=company,process=process,stage_code=stage_code,user=user,
        construction_object=construction_object,camp=camp)
    scope=ApprovalAssignment.objects.select_for_update().filter(company=company,process=process,
        stage_code=stage_code,construction_object=construction_object,camp=camp)
    current=scope.filter(user=user).first()
    if current and current.is_active:raise ValidationError('Этот согласующий уже назначен для выбранного условия.')
    if current is None:current=scope.filter(is_active=False).first()
    if current:
        current.user=user;current.is_active=True;current.changed_by=actor
        current.save(update_fields=['user','is_active','changed_by','updated_at'])
    else:
        current=ApprovalAssignment.objects.create(company=company,process=process,stage_code=stage_code,
            construction_object=construction_object,camp=camp,user=user,changed_by=actor)
    ApprovalAssignmentChange.objects.create(assignment=current,new_user=user,changed_by=actor)
    return current


@transaction.atomic
def add(*,company,process,stage_code,user,actor,construction_object=None,camp=None):
    """Add one of several approvers and keep the GPR/SMG matrices identical."""
    processes=PLAN_PROCESSES if process in PLAN_PROCESSES else (process,)
    result=None
    for item in processes:
        saved=_add_one(company=company,process=item,stage_code=stage_code,user=user,actor=actor,
            construction_object=construction_object,camp=camp)
        if item==process:result=saved
    return result or saved


def _replace_one(*, company, process, stage_code, user, actor, reason='', construction_object=None, camp=None,
        previous_user=None):
    _validate_assignment(company=company,process=process,stage_code=stage_code,user=user,
        construction_object=construction_object,camp=camp)
    query=ApprovalAssignment.objects.select_for_update().filter(company=company,process=process,stage_code=stage_code,
        construction_object=construction_object,camp=camp)
    current=query.filter(user=previous_user).first() if previous_user else query.first()
    previous=current.user if current and current.is_active else None
    if previous and previous.pk==user.pk:return current
    reason=reason.strip()
    if previous and not reason:raise ValidationError('При замене согласующего укажите причину.')
    if query.filter(user=user).exclude(pk=current.pk if current else None).exists():
        raise ValidationError('Этот согласующий уже назначен для выбранного условия.')
    if current:
        current.user=user;current.is_active=True;current.changed_by=actor
        current.save(update_fields=['user','is_active','changed_by','updated_at'])
    else:
        current=ApprovalAssignment.objects.create(company=company,process=process,stage_code=stage_code,
            construction_object=construction_object,camp=camp,user=user,changed_by=actor)
    ApprovalAssignmentChange.objects.create(assignment=current,previous_user=previous,new_user=user,changed_by=actor,reason=reason)
    return current


@transaction.atomic
def replace(*, company, process, stage_code, user, actor, reason='', construction_object=None, camp=None):
    """Keep the GPR and SMG approver matrices identical at every write entry point."""
    processes=PLAN_PROCESSES if process in PLAN_PROCESSES else (process,)
    result=None
    for item in processes:
        saved=_replace_one(company=company,process=item,stage_code=stage_code,user=user,actor=actor,
            reason=reason,construction_object=construction_object,camp=camp)
        if item==process:result=saved
    return result or saved


@transaction.atomic
def replace_user(*,company,process,stage_code,previous_user,user,actor,reason='',construction_object=None,camp=None):
    """Replace one selected approver without changing the other approvers in the same scope."""
    processes=PLAN_PROCESSES if process in PLAN_PROCESSES else (process,)
    result=None
    for item in processes:
        saved=_replace_one(company=company,process=item,stage_code=stage_code,user=user,actor=actor,
            reason=reason,construction_object=construction_object,camp=camp,previous_user=previous_user)
        if item==process:result=saved
    return result or saved


def route_preview(company, process, *, construction_object=None):
    """Resolved immutable approval route shown to the planner before submission."""
    rows=[]
    for code,(label,role) in PROCESS_STAGES[process][1].items():
        owners=assignees(company,process,code,role,construction_object=construction_object)
        rows.append({'code':code,'label':label,'role':role,'owner':owners[0] if owners else None,
            'owners':owners,'missing':not owners})
    return rows


def require_complete_route(company, process, *, construction_object=None):
    missing=[row['label'] for row in route_preview(company,process,construction_object=construction_object) if row['missing']]
    if missing:
        raise ValidationError('Перед запуском назначьте согласующих: '+', '.join(missing)+'.')


@transaction.atomic
def disable(*, company, assignment_id, actor, reason):
    """Disable one scoped rule without deleting its audited history."""
    current=ApprovalAssignment.objects.select_for_update().filter(company=company,pk=assignment_id,is_active=True).first()
    if current is None:raise ValidationError('Условие уже удалено или не найдено.')
    reason=reason.strip()
    if not reason:raise ValidationError('Укажите причину удаления условия.')
    processes=PLAN_PROCESSES if current.process in PLAN_PROCESSES else (current.process,)
    from .models import ApprovalStageTemplate
    if ApprovalStageTemplate.objects.filter(route__company=company, route__process__in=processes,
            route__is_active=True, code=current.stage_code, decision_rule='LEAD_ONE', lead_user=current.user).exists():
        raise ValidationError('Сначала замените обязательного согласующего в настройках этапа.')
    rows=ApprovalAssignment.objects.select_for_update().filter(company=company,process__in=processes,
        stage_code=current.stage_code,construction_object=current.construction_object,camp=current.camp,
        user=current.user,is_active=True)
    for row in rows:
        previous=row.user;row.is_active=False;row.changed_by=actor
        row.save(update_fields=['is_active','changed_by','updated_at'])
        ApprovalAssignmentChange.objects.create(assignment=row,previous_user=previous,new_user=None,
            changed_by=actor,reason=reason)
    return current


def sync_active(company, process):
    """Apply a replacement to open tasks without changing completed decisions."""
    if process in {'GPR','SMG'}:
        from apps.planning.task_services import sync_company
        sync_company(company);return
    if process=='RECRUITMENT':
        from apps.personnel.models import RecruitmentRequest
        from apps.personnel.recruitment_request_workflow import _sync_task
        for row in RecruitmentRequest.objects.filter(company=company,
                approval_status__in=['PROJECT_APPROVAL','LABOR_APPROVAL']).select_related(
                    'company','construction_object','created_by').iterator():
            _sync_task(row)
        return
    from apps.personnel.models import MovementReviewRequest
    from apps.personnel.departure_workflow import sync_approval_task
    for row in MovementReviewRequest.objects.filter(company=company,status__in=['PENDING_APPROVAL','RETURNED']).iterator():
        sync_approval_task(row)
