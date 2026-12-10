"""Company approval-stage owners and audited manual replacement."""
from collections import OrderedDict
import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from core.permissions import role_codes
from core.plan_approval import SECTION_ROLES
from .models import ApprovalAssignment, ApprovalAssignmentChange, User


MOVEMENT_STAGES = OrderedDict([
    ('MANAGER', ('Руководитель подразделения / проекта', 'MANAGER')),
    ('SITE_CHIEF', ('Начальник участка', 'SITE_CHIEF')),
    ('PEREVAKHTA_SPECIALIST', ('Специалист перевахты', 'PEREVAKHTA_SPECIALIST')),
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


def _tokens(value):
    return [' '.join(item.casefold().replace('ё','е').split()) for item in re.split(r'[;,\n]+',value or '') if item.strip()]


def _matches(row,department='',position=''):
    checks=[]
    department=' '.join(str(department or '').casefold().replace('ё','е').split())
    position=' '.join(str(position or '').casefold().replace('ё','е').split())
    if row.department_pattern:checks.append(any(token in department for token in _tokens(row.department_pattern)))
    if row.position_pattern:checks.append(any(token in position for token in _tokens(row.position_pattern)))
    return not checks or any(checks)


def _resolved(company, process, stage_code, *, construction_object=None, camp=None, department='', position=''):
    """Return matching rules and whether this spatial scope is configured."""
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
    scoped=[row for rank,row in ranked if rank==best]
    return [row for row in scoped if _matches(row,department,position)],True


def assignments(company, process, stage_code, *, construction_object=None, camp=None, department='', position=''):
    """Resolve all approvers from the most specific matching rule scope and personnel condition."""
    return _resolved(company,process,stage_code,construction_object=construction_object,camp=camp,
        department=department,position=position)[0]


def assignment(company, process, stage_code, *, construction_object=None, camp=None, department='', position=''):
    """Backwards-compatible first approver for callers that require one user."""
    rows=assignments(company,process,stage_code,construction_object=construction_object,camp=camp,
        department=department,position=position)
    return rows[0] if rows else None


def assignees(company, process, stage_code, expected_role=None, *, construction_object=None, camp=None,
        department='', position=''):
    """All explicitly configured approvers; any one of them may decide the stage."""
    expected_role=expected_role or stage(process,stage_code)[1]
    rows,configured=_resolved(company,process,stage_code,construction_object=construction_object,camp=camp,
        department=department,position=position)
    allowed=accepted_roles(process,stage_code,expected_role)
    if rows:
        result=[];seen=set()
        for row in rows:
            if (row.user_id in seen or not row.user.is_active or row.user.company_id!=company.pk or row.user.archived_at is not None
                    or process!='MOVEMENT' and role_codes(row.user).isdisjoint(allowed|{'ADMIN'})):continue
            seen.add(row.user_id);result.append(row.user)
        return result
    if configured:return []
    people=list(eligible_users(company,allowed)[:2])
    return people[:1] if len(people)==1 else []


def assignee(company, process, stage_code, expected_role=None, *, construction_object=None, camp=None,
        department='', position=''):
    """Backwards-compatible first owner for callers that require one user."""
    people=assignees(company,process,stage_code,expected_role,
        construction_object=construction_object,camp=camp,department=department,position=position)
    return people[0] if people else None


def authorized(user, process, stage_code, expected_role=None, *, construction_object=None, camp=None,
        department='', position=''):
    codes=role_codes(user)
    if 'ADMIN' in codes:return True
    expected_role=expected_role or stage(process,stage_code)[1]
    rows,configured=_resolved(user.company,process,stage_code,construction_object=construction_object,camp=camp,
        department=department,position=position)
    allowed = accepted_roles(process, stage_code, expected_role)
    if rows:
        selected=any(row.user_id==user.pk and row.user.is_active for row in rows)
        return selected if process=='MOVEMENT' else selected and not codes.isdisjoint(allowed)
    if configured:return False
    return not codes.isdisjoint(allowed)


def _validate_assignment(*,company,process,stage_code,user,construction_object=None,camp=None,
        department_pattern='',position_pattern=''):
    label,expected_role=stage(process,stage_code)
    if camp and process!='MOVEMENT':
        raise ValidationError('Условие по местонахождению применяется только к заявкам на заезд и выезд.')
    if user.company_id!=company.pk or not user.is_active or user.archived_at is not None:
        raise ValidationError('Выберите активного пользователя своей компании.')
    allowed=accepted_roles(process,stage_code,expected_role)
    if process!='MOVEMENT' and role_codes(user).isdisjoint(allowed|{'ADMIN'}):
        raise ValidationError(f'Для этапа «{label}» нужен пользователь с допустимой ролью или администратор.')
    if construction_object and construction_object.company_id!=company.pk:raise ValidationError('Строительный объект другой компании.')
    if camp and camp.company_id!=company.pk:raise ValidationError('Местонахождение другой компании.')
    if (department_pattern or position_pattern) and process!='MOVEMENT':
        raise ValidationError('Условия по подразделению и должности применяются только к заявкам на заезд и выезд.')


def _add_one(*,company,process,stage_code,user,actor,construction_object=None,camp=None,
        department_pattern='',position_pattern=''):
    _validate_assignment(company=company,process=process,stage_code=stage_code,user=user,
        construction_object=construction_object,camp=camp,department_pattern=department_pattern,position_pattern=position_pattern)
    scope=ApprovalAssignment.objects.select_for_update().filter(company=company,process=process,
        stage_code=stage_code,construction_object=construction_object,camp=camp,
        department_pattern=department_pattern,position_pattern=position_pattern)
    current=scope.filter(user=user).first()
    if current and current.is_active:raise ValidationError('Этот согласующий уже назначен для выбранного условия.')
    if current is None:current=scope.filter(is_active=False).first()
    if current:
        current.user=user;current.is_active=True;current.changed_by=actor
        current.save(update_fields=['user','is_active','changed_by','updated_at'])
    else:
        current=ApprovalAssignment.objects.create(company=company,process=process,stage_code=stage_code,
            construction_object=construction_object,camp=camp,department_pattern=department_pattern,
            position_pattern=position_pattern,user=user,changed_by=actor)
    ApprovalAssignmentChange.objects.create(assignment=current,new_user=user,changed_by=actor)
    return current


@transaction.atomic
def add(*,company,process,stage_code,user,actor,construction_object=None,camp=None,
        department_pattern='',position_pattern=''):
    """Add one of several approvers and keep the GPR/SMG matrices identical."""
    processes=PLAN_PROCESSES if process in PLAN_PROCESSES else (process,)
    result=None
    for item in processes:
        saved=_add_one(company=company,process=item,stage_code=stage_code,user=user,actor=actor,
            construction_object=construction_object,camp=camp,department_pattern=department_pattern,
            position_pattern=position_pattern)
        if item==process:result=saved
    return result or saved


def _replace_one(*, company, process, stage_code, user, actor, reason='', construction_object=None, camp=None,
        previous_user=None,department_pattern='',position_pattern=''):
    _validate_assignment(company=company,process=process,stage_code=stage_code,user=user,
        construction_object=construction_object,camp=camp,department_pattern=department_pattern,position_pattern=position_pattern)
    query=ApprovalAssignment.objects.select_for_update().filter(company=company,process=process,stage_code=stage_code,
        construction_object=construction_object,camp=camp,department_pattern=department_pattern,position_pattern=position_pattern)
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
            construction_object=construction_object,camp=camp,department_pattern=department_pattern,
            position_pattern=position_pattern,user=user,changed_by=actor)
    ApprovalAssignmentChange.objects.create(assignment=current,previous_user=previous,new_user=user,changed_by=actor,reason=reason)
    return current


@transaction.atomic
def replace(*, company, process, stage_code, user, actor, reason='', construction_object=None, camp=None,
        department_pattern='',position_pattern=''):
    """Keep the GPR and SMG approver matrices identical at every write entry point."""
    processes=PLAN_PROCESSES if process in PLAN_PROCESSES else (process,)
    result=None
    for item in processes:
        saved=_replace_one(company=company,process=item,stage_code=stage_code,user=user,actor=actor,
            reason=reason,construction_object=construction_object,camp=camp,
            department_pattern=department_pattern,position_pattern=position_pattern)
        if item==process:result=saved
    return result or saved


@transaction.atomic
def replace_user(*,company,process,stage_code,previous_user,user,actor,reason='',construction_object=None,camp=None,
        department_pattern='',position_pattern=''):
    """Replace one selected approver without changing the other approvers in the same scope."""
    processes=PLAN_PROCESSES if process in PLAN_PROCESSES else (process,)
    result=None
    for item in processes:
        saved=_replace_one(company=company,process=item,stage_code=stage_code,user=user,actor=actor,
            reason=reason,construction_object=construction_object,camp=camp,previous_user=previous_user,
            department_pattern=department_pattern,position_pattern=position_pattern)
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
    rows=ApprovalAssignment.objects.select_for_update().filter(company=company,process__in=processes,
        stage_code=current.stage_code,construction_object=current.construction_object,camp=current.camp,
        department_pattern=current.department_pattern,position_pattern=current.position_pattern,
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
