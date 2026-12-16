"""Collaborative formation followed by submission by an authorized plan participant."""
import hashlib,json
from datetime import timedelta
from django.core.exceptions import PermissionDenied,ValidationError
from django.db import transaction
from django.db.models import Q
from uuid import uuid4
from django.utils import timezone
from core.permissions import require_roles,role_code,role_codes,require_planning_object
from .models import PlanPreparation,DailySchedule,WorkTask,PlanFormationRule
from . import estimate_review


PROFILE_SERVICE_ROLES=('TECH_HEAD','SBO_HEAD','RMM_SERVICE')
PROFILE_SERVICE_LABELS={
    'TECH_HEAD':'Техническая служба',
    'SBO_HEAD':'Служба СБО',
    'RMM_SERVICE':'Служба РММ',
}
SERVICE_TASK_DESCRIPTION='Заполните и проверьте разделы, разрешённые вашей службе матрицей формирования. После заполнения подтвердите готовность своего раздела.'


def record(owner):
    if hasattr(owner, '_display_preparation'):
        return owner._display_preparation
    return PlanPreparation.objects.filter(**({'schedule':owner} if isinstance(owner,DailySchedule) else {'version':owner})).first()


def resource_editor_allowed(user, owner, preparation=None):
    preparation=preparation or record(owner)
    codes=role_codes(user)
    if 'ADMIN' in codes:return True
    if codes.isdisjoint({'MANAGER','SITE_CHIEF'}) or not preparation:return False
    return preparation.manager_id==user.pk and not preparation.returned_to_planner_at


def project_approver_allowed(user,owner):
    """Either appointed project manager/site chief may close the shared stage."""
    return bool(role_codes(user) & {'MANAGER','SITE_CHIEF'}) and resource_editor_allowed(user,owner)


def required_service_roles(owner):
    """Only matrix-configured services participate in this plan's resource round."""
    process='SMG' if isinstance(owner,DailySchedule) else 'GPR'
    configured=set(PlanFormationRule.objects.filter(
        company=owner.company,process=process,role_code__in=PROFILE_SERVICE_ROLES,
    ).filter(Q(construction_object__isnull=True)|Q(construction_object_id=owner.construction_object_id)
    ).values_list('role_code',flat=True))
    return [role for role in PROFILE_SERVICE_ROLES if role in configured]


def eligible_service_users(owner,role):
    from apps.accounts.models import User
    process='SMG' if isinstance(owner,DailySchedule) else 'GPR'
    rules=PlanFormationRule.objects.filter(
        company=owner.company,process=process,role_code=role,
    ).filter(Q(construction_object__isnull=True)|Q(construction_object_id=owner.construction_object_id))
    users=User.objects.filter(company=owner.company,is_active=True).filter(
        Q(role__code=role)|Q(access_groups__role__code=role)|Q(access_group__role__code=role)
    ).distinct()
    if rules.filter(users__isnull=True).exists():return users
    return users.filter(plan_formation_rules__in=rules).distinct()


def service_role(user,owner,preparation=None):
    """Resolve the service role from all access groups and the assigned task."""
    available=[role for role in required_service_roles(owner) if role in role_codes(user)]
    if not available:return None
    preparation=preparation or record(owner)
    if preparation:
        task=service_tasks(owner,preparation).filter(
            assigned_to=user,target_role__in=available,status__in=['OPEN','IN_REVIEW','DONE'],
        ).order_by('-pk').first()
        if task:return task.target_role
    primary=role_code(user)
    if primary in available:return primary
    return available[0] if len(available)==1 else None


def service_tasks(owner,preparation=None,all_rounds=False):
    preparation=preparation or record(owner)
    if not preparation:return WorkTask.objects.none()
    prefix=f'profile-resources:{preparation.pk}:'
    if not all_rounds:prefix+=f'{preparation.services_round}:'
    key={'schedule':owner} if isinstance(owner,DailySchedule) else {'version':owner}
    return WorkTask.objects.filter(key__startswith=prefix,company=owner.company,**key)


def return_tasks(owner,preparation=None):
    preparation=preparation or record(owner)
    if not preparation:return WorkTask.objects.none()
    key={'schedule':owner} if isinstance(owner,DailySchedule) else {'version':owner}
    return WorkTask.objects.filter(key__startswith=f'prepare-return:{preparation.pk}:',company=owner.company,**key)


def services_ready(owner,preparation=None):
    preparation=preparation or record(owner)
    roles=required_service_roles(owner)
    if not roles:return True
    if not preparation or not preparation.services_round:return False
    tasks=service_tasks(owner,preparation)
    return tasks.filter(target_role__in=roles,status='DONE').count()==len(roles)


def services_current(owner,preparation=None):
    preparation=preparation or record(owner)
    if not required_service_roles(owner):return True
    return bool(preparation and services_ready(owner,preparation)
        and preparation.services_fingerprint==resource_signature(owner))


def service_editor_allowed(user,owner,preparation=None):
    preparation=preparation or record(owner)
    role=service_role(user,owner,preparation)
    if role not in PROFILE_SERVICE_ROLES:return False
    if not preparation or role not in required_service_roles(owner):return False
    process='SMG' if isinstance(owner,DailySchedule) else 'GPR'
    if not PlanFormationRule.objects.filter(
        company=owner.company,process=process,role_code=role,
    ).filter(Q(construction_object__isnull=True)|Q(construction_object_id=owner.construction_object_id)
    ).filter(Q(users__isnull=True)|Q(users=user)).exists():return False
    # A service that has already confirmed its section may still correct it
    # while another service is working.  The first saved correction reopens
    # its task (see service_changed below).  Once every service has confirmed,
    # the whole resource round is frozen for profile services.
    if services_ready(owner,preparation):return False
    task=service_tasks(owner,preparation).filter(
        target_role=role,status__in=['OPEN','IN_REVIEW','DONE'],
    ).order_by('-pk').first()
    if not task:return False
    from .task_services import is_executor
    return is_executor(user,task)


def service_can_confirm(user,owner,preparation=None):
    """Only an active task needs confirmation; DONE remains editable for now."""
    preparation=preparation or record(owner)
    role=service_role(user,owner,preparation)
    if not preparation or not service_editor_allowed(user,owner,preparation):return False
    return service_tasks(owner,preparation).filter(
        target_role=role,status__in=['OPEN','IN_REVIEW'],
    ).exists()


def service_changed(user,owner):
    """Revoke this service's confirmation after its successful resource edit."""
    preparation=record(owner)
    role=service_role(user,owner,preparation)
    if role not in PROFILE_SERVICE_ROLES:return False
    if not preparation:return False
    task=service_tasks(owner,preparation).filter(target_role=role).order_by('-pk').first()
    if not task or task.status!='DONE':return False
    # All-DONE is a hard lock. Normally the edit permission check prevents
    # reaching this branch; keep the guard for callers added in the future.
    if services_ready(owner,preparation):
        raise PermissionDenied('Все профильные службы завершили работу. Ресурсная часть зафиксирована.')
    from .task_services import state
    state(task,'OPEN',user,'После подтверждения внесены изменения. Проверьте раздел и подтвердите его повторно.')
    if preparation.services_fingerprint:
        preparation.services_fingerprint=''
        preparation.save(update_fields=['services_fingerprint','updated_at'])
    return True


def resource_signature(owner):
    from .resource_targets import assignment_values
    data={'assignments':assignment_values(owner)}
    from .resource_links import binding_values
    links=binding_values(owner)
    if links:data['resource_work_links']=links
    if isinstance(owner,DailySchedule):data['resources']=list(owner.entries.exclude(kind='work').order_by('pk').values())
    else:
        start,end=estimate_review.review_period(owner)
        data['resources']=list(owner.resource_allocations.filter(month__range=(start,end)).order_by('pk').values())
    from apps.works.models import ProjectWork,ProjectWorkItem
    ids=estimate_review.work_ids(owner)
    data['work_catalog']=list(ProjectWork.objects.filter(company=owner.company,pk__in=ids).order_by('pk').values('pk','unit','kind'))
    data['work_items']=list(ProjectWorkItem.objects.filter(company=owner.company,project_work_id__in=ids).order_by('pk').values('pk','project_work_id','quantity_per_unit','unit','parent_id'))
    if isinstance(owner,DailySchedule):
        data['work_inputs']=[{'work':e.metadata['id'],'rows':[{k:r.get(k) for k in ('date','item_id','quantity')} for r in e.rows]} for e in owner.entries.filter(kind='work').order_by('pk')]
    else:data['work_inputs']=list(estimate_review.review_allocations(owner).order_by('pk').values('work_id','month','quantity','item_quantities','selected_item_ids'))
    for rows in data.values():
        for row in rows:
            row.pop('updated_at',None);row.pop('created_at',None)
            # New parent-work provenance belongs to work entries. Keep existing
            # resource confirmations valid when this nullable field is added.
            if row.get('kind')!='work':row.pop('gpr_work_id',None)
            if not row.get('selected_item_ids'):row.pop('selected_item_ids',None)
    return hashlib.sha256(json.dumps(data,sort_keys=True,default=str).encode()).hexdigest()


def require_resource_editor(user,owner):
    require_roles(user,{'ADMIN','MANAGER','SITE_CHIEF'})
    if user.company_id!=owner.company_id:raise PermissionDenied
    preparation=record(owner)
    if not resource_editor_allowed(user,owner,preparation):raise PermissionDenied('Ресурсы формирует назначенный руководитель проекта или начальник участка.')
    if owner.status not in {'DRAFT','REJECTED'}:raise ValidationError('Ресурсы меняются только в черновике.')
    return preparation


@transaction.atomic
def handoff(user,owner,manager,estimator):
    require_roles(user,{'ADMIN','PLANNER'})
    if owner.company_id!=user.company_id:raise PermissionDenied
    require_planning_object(user,owner.construction_object_id)
    owners=type(owner).objects.select_for_update()
    if not isinstance(owner,DailySchedule):
        owners=owners.defer('snapshot')
    owner=owners.get(pk=owner.pk,company=user.company)
    if owner.status not in {'DRAFT','REJECTED'}:raise ValidationError('Передать можно только черновик плана.')
    if manager.company_id!=owner.company_id or not manager.is_active or role_codes(manager).isdisjoint({'MANAGER','SITE_CHIEF'}):raise ValidationError('Выберите действующего руководителя проекта или начальника участка своей компании.')
    key={'schedule':owner} if isinstance(owner,DailySchedule) else {'version':owner}
    preparation,created=PlanPreparation.objects.get_or_create(**key,defaults={'company':owner.company,'manager':manager,'handed_by':user,'resources_fingerprint':'','resources_ready_at':None,'resources_ready_by':None,'services_round':0,'services_dispatched_at':None,'services_dispatched_by':None,'services_fingerprint':'','returned_to_planner_at':None,'returned_to_planner_by':None,'return_comment':''})
    if not created:
        preparation.manager=manager
        preparation.handed_by=user
        preparation.resources_fingerprint=''
        preparation.resources_ready_at=None
        preparation.resources_ready_by=None
        preparation.services_fingerprint=''
        preparation.returned_to_planner_at=None
        preparation.returned_to_planner_by=None
        preparation.return_comment=''
        preparation.save(update_fields=['manager','handed_by','resources_fingerprint','resources_ready_at','resources_ready_by','services_fingerprint','returned_to_planner_at','returned_to_planner_by','return_comment','updated_at'])
    # The former additional-participants field is no longer part of the
    # workflow. Clear legacy assignments so they cannot keep hidden access.
    preparation.resource_editors.clear()
    from .task_services import state
    # Re-saving the project participant must not cancel service assignments.
    # Service assignees are maintained separately by delegate_services().
    for returned_task in return_tasks(owner,preparation).filter(status__in=['OPEN','IN_REVIEW']):
        state(returned_task,'SUPERSEDED',user,'План повторно передан руководителю.')
    task=estimate_review.assign(user,owner,estimator)
    from .task_services import ensure
    candidates=resource_tasks(owner,preparation).select_for_update()
    worktask=candidates.filter(status__in=['OPEN','IN_REVIEW']).order_by('-pk').first()
    if worktask is None:
        previous=candidates.order_by('-pk').first()
        task_key=(f'prepare-resources:{preparation.pk}:retry:{uuid4()}' if previous and previous.status=='CLOSED_ADMIN' else previous.key if previous else f'prepare-resources:{preparation.pk}')
        worktask=ensure(owner.company,task_key,kind='RESOURCES',title='Определить ресурсы для выполнения работ',description='Работы параллельно проверяет сметчик. Совместно подготовьте ресурсную часть; после подтверждения проверьте маршрут и запустите согласование сами либо передайте запуск планировщику.',assigned_to=manager,created_by=user,construction_object_id=owner.construction_object_id,**key)
    reassigned = worktask.assigned_to_id != manager.pk
    if reassigned:
        worktask.assigned_to=manager
        worktask.save(update_fields=['assigned_to'])
    from .task_services import event
    event(worktask,user,'Передано на формирование',f'Ресурсная часть: {manager.full_name}. Работы параллельно переданы сметчику.')
    if worktask.status!='OPEN':state(worktask,'OPEN',user,'Работы переданы на подготовку ресурсов.')
    if reassigned:
        from .task_mail import queue_task
        queue_task(worktask, repeat=True)
    return preparation


@transaction.atomic
def return_to_planner(user,owner,comment):
    comment=(comment or '').strip()
    if not comment:raise ValidationError('Укажите причину возврата планировщику.')
    if len(comment)>4000:raise ValidationError('Причина возврата слишком длинная.')
    if owner.company_id!=user.company_id:raise PermissionDenied
    owner=type(owner).objects.select_for_update().get(pk=owner.pk,company=user.company)
    preparation=require_resource_editor(user,owner)
    preparation=PlanPreparation.objects.select_for_update().get(pk=preparation.pk)
    from .task_services import ensure,state,event
    for task in service_tasks(owner,preparation,all_rounds=True).filter(status__in=['OPEN','IN_REVIEW']):
        state(task,'SUPERSEDED',user,'План возвращён планировщику.')
    preparation.returned_to_planner_at=timezone.now()
    preparation.returned_to_planner_by=user
    preparation.return_comment=comment
    preparation.services_round=0;preparation.services_dispatched_at=None
    preparation.services_dispatched_by=None;preparation.services_fingerprint=''
    preparation.resources_ready_at=None;preparation.resources_ready_by=None
    preparation.resources_fingerprint=''
    preparation.save(update_fields=['returned_to_planner_at','returned_to_planner_by','return_comment','services_round','services_dispatched_at','services_dispatched_by','services_fingerprint','resources_ready_at','resources_ready_by','resources_fingerprint','updated_at'])
    manager_task=resource_tasks(owner,preparation).filter(status__in=['OPEN','IN_REVIEW']).order_by('-pk').first()
    if manager_task:
        event(manager_task,user,'Возвращено планировщику',comment)
        state(manager_task,'IN_REVIEW',user,comment)
    key={'schedule':owner} if isinstance(owner,DailySchedule) else {'version':owner}
    from .plan_ownership import responsible_planner
    task=ensure(owner.company,f'prepare-return:{preparation.pk}:{uuid4()}',kind='REMARK',
        title='Исправить план по замечаниям руководителя',description=comment,
        assigned_to=responsible_planner(owner),created_by=user,construction_object_id=owner.construction_object_id,parent=manager_task,**key)
    return task


def _service_round_predates_return(owner, current):
    """Old delegation saves changed services_dispatched_at even when no task changed."""
    if isinstance(owner,DailySchedule) or owner.status!='REJECTED':
        return False
    from .models import GlobalPlanDecision
    returned_at=GlobalPlanDecision.objects.filter(
        review__version=owner,review__number=owner.approval_round,action='REJECT',
    ).order_by('-created_at').values_list('created_at',flat=True).first()
    # A repeat, a targeted return or fresh decisions already started work on this revision.
    return bool(returned_at and not current.filter(updated_at__gte=returned_at).exists())


@transaction.atomic
def delegate_services(user,owner,assignees):
    if owner.company_id!=user.company_id:raise PermissionDenied
    owner=type(owner).objects.select_for_update().get(pk=owner.pk,company=user.company)
    preparation=require_resource_editor(user,owner)
    preparation=PlanPreparation.objects.select_for_update().get(pk=preparation.pk)
    roles=required_service_roles(owner)
    if not roles:raise ValidationError('Для этого плана не настроены правила профильных служб.')
    eligible={role:eligible_service_users(owner,role) for role in roles}
    missing=[PROFILE_SERVICE_LABELS[role] for role in roles if not eligible[role].exists()]
    if missing:raise ValidationError('Не назначены активные исполнители: '+', '.join(missing)+'.')
    selected={}
    for role in roles:
        candidate=(assignees or {}).get(role)
        candidate_id=getattr(candidate,'pk',candidate)
        selected[role]=eligible[role].filter(pk=candidate_id).first()
        if not selected[role]:
            raise ValidationError(f'Выберите сотрудника для «{PROFILE_SERVICE_LABELS[role]}».')
    from .task_services import ensure,state,event
    current=service_tasks(owner,preparation).select_for_update()
    # Restart on first dispatch after a return or when completed resources change. For
    # an unfinished round, however, keep the existing tasks: the manager may
    # add a missed service or replace one assignee without making the other
    # services repeat work that they have already confirmed.
    new_round=(not preparation.services_round
        or _service_round_predates_return(owner,current)
        or services_ready(owner,preparation) and not services_current(owner,preparation)
        or current.filter(status='CLOSED_ADMIN').exists())
    if new_round:
        for task in service_tasks(owner,preparation,all_rounds=True).filter(status__in=['OPEN','IN_REVIEW']):
            state(task,'SUPERSEDED',user,'Начат новый раунд заполнения ресурсов.')
        preparation.services_round+=1
        current=WorkTask.objects.none()
    key={'schedule':owner} if isinstance(owner,DailySchedule) else {'version':owner}
    parent=resource_tasks(owner,preparation).filter(status__in=['OPEN','IN_REVIEW']).order_by('-pk').first()
    changed=new_round
    for role in roles:
        label=PROFILE_SERVICE_LABELS[role]
        task=current.filter(target_role=role).order_by('-pk').first() if not new_round else None
        if task is None:
            task=ensure(owner.company,f'profile-resources:{preparation.pk}:{preparation.services_round}:{role}',kind='RESOURCES',
            title=f'Заполнить ресурсы: {label}',
            description=SERVICE_TASK_DESCRIPTION,
            assigned_to=selected[role],target_role=role,
            created_by=user,construction_object_id=owner.construction_object_id,parent=parent,**key)
            changed=True
        assignee_changed=task.assigned_to_id!=selected[role].pk
        if assignee_changed:
            previous=str(task.assigned_to) if task.assigned_to_id else 'не назначен'
            task.assigned_to=selected[role]
            task.started_at=None
            task.save(update_fields=['assigned_to','started_at','updated_at'])
            event(task,user,'Переназначено',f'{previous} → {selected[role]}')
            changed=True
        if task.status not in {'OPEN','IN_REVIEW'} and (task.status!='DONE' or assignee_changed):
            state(task,'OPEN',user,'Задание выдано выбранному сотруднику профильной службы.')
            changed=True
    if not changed:
        return preparation
    preparation.services_dispatched_at=timezone.now()
    preparation.services_dispatched_by=user
    preparation.services_fingerprint=''
    preparation.resources_ready_at=None
    preparation.resources_ready_by=None
    preparation.resources_fingerprint=''
    preparation.save(update_fields=['services_round','services_dispatched_at','services_dispatched_by','services_fingerprint','resources_ready_at','resources_ready_by','resources_fingerprint','updated_at'])
    if parent:event(parent,user,'Передано профильным службам',', '.join(
        f'{PROFILE_SERVICE_LABELS[role]} — {selected[role]}' for role in roles
    ))
    return preparation


@transaction.atomic
def repeat_services(user,owner):
    """Reopen the current service tasks and repeat their email notices."""
    if owner.company_id!=user.company_id:raise PermissionDenied
    owner=type(owner).objects.select_for_update().get(pk=owner.pk,company=user.company)
    preparation=require_resource_editor(user,owner)
    preparation=PlanPreparation.objects.select_for_update().get(pk=preparation.pk)
    roles=required_service_roles(owner)
    tasks=list(service_tasks(owner,preparation).select_for_update().filter(target_role__in=roles).select_related('assigned_to'))
    by_role={task.target_role:task for task in tasks}
    missing=[PROFILE_SERVICE_LABELS[role] for role in roles if role not in by_role]
    if missing:raise ValidationError('Сначала назначьте исполнителей: '+', '.join(missing)+'.')
    if any(task.status=='CLOSED_ADMIN' for task in tasks):
        return delegate_services(user,owner,{role:by_role[role].assigned_to for role in roles})
    from .task_services import state,event
    from .task_mail import queue_task
    for role in roles:
        task=by_role[role]
        if task.status!='OPEN':
            state(task,'OPEN',user,'Задание повторно направлено профильной службе.')
        else:
            event(task,user,'Повторно направлено','Исполнителю повторно отправлено уведомление по активному заданию.')
        queue_task(task,repeat=True)
    preparation.services_dispatched_at=timezone.now()
    preparation.services_dispatched_by=user
    preparation.services_fingerprint=''
    preparation.resources_ready_at=None;preparation.resources_ready_by=None
    preparation.resources_fingerprint=''
    preparation.save(update_fields=['services_dispatched_at','services_dispatched_by','services_fingerprint','resources_ready_at','resources_ready_by','resources_fingerprint','updated_at'])
    return preparation


@transaction.atomic
def return_services(user,owner,roles,comment):
    """Return only selected completed service sections with a required comment."""
    comment=(comment or '').strip()
    if not comment:raise ValidationError('Укажите комментарий для профильных служб.')
    if len(comment)>4000:raise ValidationError('Комментарий слишком длинный.')
    if owner.company_id!=user.company_id:raise PermissionDenied
    owner=type(owner).objects.select_for_update().get(pk=owner.pk,company=user.company)
    preparation=require_resource_editor(user,owner)
    preparation=PlanPreparation.objects.select_for_update().get(pk=preparation.pk)
    required=required_service_roles(owner)
    selected=[role for role in required if role in set(roles or [])]
    if not selected:raise ValidationError('Выберите хотя бы одну службу для возврата.')
    tasks=list(service_tasks(owner,preparation).select_for_update().filter(
        target_role__in=selected).select_related('assigned_to'))
    by_role={task.target_role:task for task in tasks}
    missing=[PROFILE_SERVICE_LABELS[role] for role in selected if role not in by_role]
    if missing:raise ValidationError('Задания служб не найдены: '+', '.join(missing)+'.')
    unavailable=[PROFILE_SERVICE_LABELS[role] for role in selected if by_role[role].status!='DONE']
    if unavailable:raise ValidationError('Вернуть можно только уже подтверждённые разделы: '+', '.join(unavailable)+'.')
    from .task_services import state,event
    from .task_mail import queue_task
    for role in selected:
        task=by_role[role]
        task.description=f'Возвращено на доработку.\nКомментарий: {comment}\n\n{SERVICE_TASK_DESCRIPTION}'
        task.save(update_fields=['description','updated_at'])
        state(task,'OPEN',user,comment)
        event(task,user,'Возвращено на доработку',comment)
        queue_task(task,repeat=True)
    preparation.services_dispatched_at=timezone.now()
    preparation.services_dispatched_by=user
    preparation.services_fingerprint=''
    preparation.resources_ready_at=None;preparation.resources_ready_by=None
    preparation.resources_fingerprint=''
    preparation.save(update_fields=['services_dispatched_at','services_dispatched_by','services_fingerprint','resources_ready_at','resources_ready_by','resources_fingerprint','updated_at'])
    parent=resource_tasks(owner,preparation).filter(status__in=['OPEN','IN_REVIEW']).order_by('-pk').first()
    if parent:event(parent,user,'Возвращено профильным службам',
        ', '.join(PROFILE_SERVICE_LABELS[role] for role in selected)+': '+comment)
    return [by_role[role] for role in selected]


@transaction.atomic
def service_ready(user,owner,*,admin_task_id=None):
    if owner.company_id!=user.company_id:raise PermissionDenied
    owner=type(owner).objects.select_for_update().get(pk=owner.pk,company=user.company)
    if owner.status not in {'DRAFT','REJECTED'}:raise ValidationError('Ресурсы меняются только в черновике.')
    preparation=record(owner)
    if not preparation or not preparation.services_round or preparation.returned_to_planner_at:
        raise PermissionDenied
    from .task_services import is_executor,state
    active=service_tasks(owner,preparation).select_for_update().filter(
        kind='RESOURCES',status__in=['OPEN','IN_REVIEW'])
    if admin_task_id is not None:
        if 'ADMIN' not in role_codes(user):raise PermissionDenied
        task=active.filter(pk=admin_task_id,target_role__in=required_service_roles(owner)).first()
        if not task:raise ValidationError('Задание службы уже выполнено или больше не активно.')
        note=f'Администратор подтвердил раздел «{PROFILE_SERVICE_LABELS[task.target_role]}».'
    else:
        role=service_role(user,owner,preparation)
        if not service_editor_allowed(user,owner,preparation):raise PermissionDenied
        task=active.filter(target_role=role).order_by('-pk').first()
        if not task:raise ValidationError('Активного задания для вашей службы нет.')
        if not is_executor(user,task):raise PermissionDenied
        if not task.assigned_to_id:
            task.assigned_to=user;task.started_at=task.started_at or timezone.now()
            task.save(update_fields=['assigned_to','started_at','updated_at'])
        note='Раздел ресурсов заполнен и проверен.'
    state(task,'DONE',user,note)
    preparation.services_fingerprint=resource_signature(owner) if services_ready(owner,preparation) else ''
    preparation.save(update_fields=['services_fingerprint','updated_at'])
    return task


def sync_ready_task(owner,preparation=None,actor=None):
    """Close a legacy active manager task when its resources are already current."""
    preparation=preparation or record(owner)
    if not preparation or not preparation.resources_ready_at:
        return False
    if preparation.resources_fingerprint!=resource_signature(owner):
        return False
    from .task_services import state
    tasks=list(resource_tasks(owner,preparation).filter(status__in=['OPEN','IN_REVIEW']))
    for task in tasks:
        state(task,'DONE',actor or preparation.resources_ready_by,
            'Ресурсы подтверждены руководителем проекта, начальником участка или администратором.')
    return bool(tasks)


@transaction.atomic
def ready(user,owner):
    if owner.company_id!=user.company_id:raise PermissionDenied
    owner=type(owner).objects.select_for_update().get(pk=owner.pk,company=user.company)
    preparation=require_resource_editor(user,owner)
    if not preparation:raise ValidationError('Планировщик должен передать работы руководителю и сметчику.')
    if required_service_roles(owner) and not preparation.services_round:
        raise ValidationError('Сначала передайте ресурсы профильным службам.')
    if not services_ready(owner,preparation):
        raise ValidationError('Дождитесь подтверждения всех профильных служб.')
    if not services_current(owner,preparation):
        raise ValidationError('После подтверждения служб ресурсы изменились. Передайте их службам повторно.')
    preparation.resources_fingerprint=resource_signature(owner);preparation.resources_ready_at=timezone.now()
    preparation.resources_ready_by=user
    preparation.save(update_fields=['resources_fingerprint','resources_ready_at','resources_ready_by','updated_at'])
    sync_ready_task(owner,preparation,user)
    if not isinstance(owner,DailySchedule):
        from .plan_ownership import responsible_planner
        from .task_services import ensure,state
        planner=responsible_planner(owner)
        key=f'gpr-submit:{owner.pk}:{preparation.pk}'
        task=WorkTask.objects.filter(company=owner.company,key=key).first()
        if task and task.status=='CLOSED_ADMIN':
            key=f'{key}:retry:{uuid4()}'
            task=None
        task=task or ensure(owner.company,key,kind='SUBMISSION',
            title='Запустить согласование ГПР',
            description='Ресурсная часть подтверждена. Проверьте маршрут и запустите согласование ГПР.',
            assigned_to=planner,target_role='' if planner else 'PLANNER',created_by=user,
            version=owner,construction_object_id=owner.construction_object_id,
            due_date=timezone.localdate()+timedelta(days=1))
        if task.assigned_to_id!=(planner.pk if planner else None) or task.target_role!=('' if planner else 'PLANNER'):
            task.assigned_to=planner;task.target_role='' if planner else 'PLANNER'
            task.save(update_fields=['assigned_to','target_role','updated_at'])
        if task.status not in {'OPEN','IN_REVIEW'}:state(task,'OPEN',user,'Ресурсная часть подтверждена повторно.')
        from .task_mail import queue_task
        queue_task(task)
    return preparation


def require_submission(user,owner):
    require_roles(user,{'ADMIN','PLANNER','MANAGER','SITE_CHIEF'})
    if user.company_id!=owner.company_id:raise PermissionDenied
    preparation=record(owner)
    if not preparation:raise ValidationError('Сначала передайте работы руководителю проекта и сметчику.')
    if not submission_actor_allowed(user,owner,preparation):
        raise PermissionDenied('Запустить согласование может планировщик или назначенный руководитель проекта / начальник участка.')
    from core.permissions import require_planning_object
    if preparation.manager_id!=user.pk:require_planning_object(user,owner.construction_object_id)
    from apps.resources.catalogue_review import require_reviewed
    require_reviewed(owner)
    if not services_current(owner,preparation):raise ValidationError('Профильные службы должны подтвердить актуальные ресурсы.')
    if not preparation.resources_ready_at or preparation.resources_fingerprint!=resource_signature(owner):raise ValidationError('Руководитель проекта или начальник участка должен подтвердить ресурсную часть. После изменений подтвердите ресурсы заново.')
    # Resource and departmental approval may start while the estimator is
    # still checking prices. Final approval remains gated by that check.


def submission_actor_allowed(user,owner,preparation=None):
    """Allow the planner or this plan's appointed project participant to submit."""
    if user.company_id!=owner.company_id:return False
    codes=role_codes(user)
    if not codes.isdisjoint({'ADMIN','PLANNER'}):return True
    preparation=preparation or record(owner)
    return bool(preparation and not preparation.returned_to_planner_at
        and preparation.manager_id==user.pk and not codes.isdisjoint({'MANAGER','SITE_CHIEF'}))


def submitted(owner,user):
    preparation=record(owner)
    if preparation:
        from .task_services import state
        for task in resource_tasks(owner,preparation).filter(status__in=['OPEN','IN_REVIEW']):state(task,'DONE',user,'Ресурсы определены, план отправлен на согласование.')
        for task in WorkTask.objects.filter(
                company=owner.company,status__in=['OPEN','IN_REVIEW'],
                key__startswith=f'gpr-submit:{owner.pk}:'):
            state(task,'DONE',user,'ГПР отправлен на согласование.')


def task_context(user,owner,preparation=None):
    """Show actual task state after handing a plan over, without recreating tasks."""
    preparation=preparation or record(owner)
    manager_task=resource_tasks(owner,preparation).order_by('-pk').first() if preparation else None
    latest=owner.estimate_reviews.order_by('-pk').first()
    estimator_task=latest.work_tasks.filter(kind='ESTIMATE').order_by('-pk').first() if latest else None
    from .task_services import visible
    from django.urls import reverse
    allowed=set(visible(user).filter(pk__in=[t.pk for t in [manager_task,estimator_task] if t]).values_list('pk',flat=True))
    return {'preparation_manager_task':manager_task,'preparation_estimator_task':estimator_task,
            'preparation_manager_task_url':reverse('planning:task_detail',args=[manager_task.pk]) if manager_task and manager_task.pk in allowed else '',
            'preparation_estimator_task_url':reverse('planning:task_detail',args=[estimator_task.pk]) if estimator_task and estimator_task.pk in allowed else ''}


def service_context(user,owner,preparation=None):
    preparation=preparation or record(owner)
    roles=required_service_roles(owner)
    tasks={task.target_role:task for task in service_tasks(owner,preparation)} if preparation else {}
    from .task_services import visible
    visible_ids=set(visible(user).filter(pk__in=[task.pk for task in tasks.values()]).values_list('pk',flat=True))
    from django.urls import reverse
    rows=[{'role':role,'label':PROFILE_SERVICE_LABELS[role],'task':tasks.get(role),
        'assignee':tasks[role].assigned_to if role in tasks else None,
        'task_url':reverse('planning:task_detail',args=[tasks[role].pk]) if role in tasks and tasks[role].pk in visible_ids else '',
        'done':bool(tasks.get(role) and tasks[role].status=='DONE')} for role in roles]
    dispatched=bool(preparation and preparation.services_round)
    complete=services_ready(owner,preparation)
    current=services_current(owner,preparation)
    manager=bool(preparation and not preparation.returned_to_planner_at and resource_editor_allowed(user,owner,preparation)
        and owner.status in {'DRAFT','REJECTED'})
    admin=manager and dispatched and 'ADMIN' in role_codes(user)
    confirmations=[row for row in rows if admin and row['task'] and row['task'].kind=='RESOURCES'
                   and row['task'].status in {'OPEN','IN_REVIEW'}]
    return {'admin_service_confirmations':confirmations,'profile_service_rows':rows,'profile_services_required':bool(roles),
        'profile_services_dispatched':dispatched,'profile_services_ready':complete,
        'profile_services_current':current,
        'can_delegate_services':manager and bool(roles),
        'can_repeat_services':manager and dispatched and bool(tasks),
        'can_return_services':manager and complete,
        'service_return_url':reverse('planning:preparation_smg' if isinstance(owner,DailySchedule) else 'planning:preparation_gpr',args=[owner.pk]),
        'service_return_popover_id':f'{"smg" if isinstance(owner,DailySchedule) else "gpr"}-return-services-{owner.pk}',
        'service_return_to_smg':isinstance(owner,DailySchedule),
        'can_complete_service':not admin and owner.status in {'DRAFT','REJECTED'} and service_can_confirm(user,owner,preparation),
        'can_return_to_planner':manager,'preparation_returned':bool(preparation and preparation.returned_to_planner_at),
        'preparation_return_comment':preparation.return_comment if preparation else ''}


def require_resource_input(user,owner):
    """Planner may draft resources; manager confirmation stays separate."""
    if role_code(user)=='PLANNER' and (isinstance(owner,DailySchedule) or owner.workspace_id and not owner.workspace.parent_gpr_id):
        if user.company_id!=owner.company_id or not isinstance(owner,DailySchedule) and owner.workspace.is_archived:raise PermissionDenied
        require_planning_object(user,owner.construction_object_id)
        if owner.status not in {'DRAFT','REJECTED'}:raise ValidationError('Ресурсы меняются только в черновике.')
        return record(owner)
    return require_resource_editor(user,owner)


def resource_tasks(owner,preparation=None):
    preparation=preparation or record(owner)
    if not preparation:return WorkTask.objects.none()
    base=f'prepare-resources:{preparation.pk}'
    key={'schedule':owner} if isinstance(owner,DailySchedule) else {'version':owner}
    return WorkTask.objects.filter(Q(key=base)|Q(key__startswith=base+':retry:'),company=owner.company,**key)
