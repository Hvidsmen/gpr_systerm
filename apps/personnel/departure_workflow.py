from datetime import timedelta
import re

from django.core.exceptions import ValidationError,PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.permissions import role_code
from apps.planning.models import WorkTask
from apps.planning.task_services import ensure,event as task_event,state
from .models import ArrivalPreparation,CampStay,HousingEvent,MovementRecommendationOverride,MovementReviewEvent,MovementReviewRequest,Person

LEGACY_ROUTE=[
    ('MANAGER','Руководитель подразделения / проекта'),('SITE_CHIEF','Начальник участка'),
    ('PEREVAKHTA_SPECIALIST','Специалист перевахты'),
    ('SBO_RMM','СБО и РММ'),('RMM_MECHANIZATION','РММ и механизация'),
    ('DINING','Столовая'),('AHO','АХО'),
    ('DUDINKA_HEAD','Руководитель ОП Дудинка'),
    ('DUDINKA_SECURITY_DEPUTY','Заместитель руководителя ОП по безопасности'),
    ('CHIEF_MECHANIC','Главный механик'),('PARAMEDIC','Фельдшер'),
    ('PERSONNEL_SPECIALIST','Специалист по персоналу'),
    ('LABOR_ECONOMIST','Эксперт по экономике труда и заработной плате'),
]
ROUTE=[
    ('MANAGER','Руководитель подразделения / проекта'),('SITE_CHIEF','Начальник участка'),
    ('PEREVAKHTA_SPECIALIST','Специалист перевахты'),
    ('SBO','СБО'),('RMM','РММ'),('MECHANIZATION','Механизация'),
    ('DINING','Столовая'),('AHO','АХО'),
    ('DUDINKA_HEAD','Руководитель ОП Дудинка'),
    ('DUDINKA_SECURITY_DEPUTY','Заместитель руководителя ОП по безопасности'),
    ('CHIEF_MECHANIC','Главный механик'),('PARAMEDIC','Фельдшер'),
    ('PERSONNEL_SPECIALIST','Специалист по персоналу'),
    ('LABOR_ECONOMIST','Эксперт по экономике труда и заработной плате'),
]
COMBINED_ROUTE = [*LEGACY_ROUTE[:3], ('SBO', 'СБО'), *LEGACY_ROUTE[4:]]
FIRST_GATE=('MANAGER','SITE_CHIEF')
ROLE_LABELS=dict([*LEGACY_ROUTE,*ROUTE])


def route_definition(row=None):
    stored=getattr(row,'approval_route',None) or {}
    if 'SBO_RMM' in stored and 'SBO' not in stored:
        return LEGACY_ROUTE
    if 'RMM_MECHANIZATION' in stored:
        return COMBINED_ROUTE
    return ROUTE


def parallel_codes(row=None):
    return {code for code,_ in route_definition(row)[3:]}


PARALLEL=parallel_codes()

def initial_route(definition=None):
    return {code:{'status':'PENDING' if code in FIRST_GATE else 'WAITING','comment':'','actor':'','at':'',
        'assignees':[],'pool':[]} for code,_ in (definition or ROUTE)}

def normalize_first_gate(route):
    """Keep legacy active routes compatible with the manager OR site-chief gate."""
    if any(route[code].get('status')=='APPROVED' for code in FIRST_GATE):
        for code in FIRST_GATE:
            if route[code].get('status') in {'PENDING','WAITING'}:route[code]['status']='SKIPPED'
        if route['PEREVAKHTA_SPECIALIST'].get('status')=='WAITING':route['PEREVAKHTA_SPECIALIST']['status']='PENDING'
    else:
        for code in FIRST_GATE:
            if route[code].get('status')=='WAITING':route[code]['status']='PENDING'
    return route

def route_for(row):
    route=initial_route(route_definition(row))
    if not row.approval_route and row.status not in {'PENDING_APPROVAL','RETURNED'}:
        for code in route:route[code]['status']='APPROVED'
    route.update(row.approval_route or {})
    if row.status in {'PENDING_APPROVAL','RETURNED'}:normalize_first_gate(route)
    return route

def active_route_roles(row):
    if row.status not in {'PENDING_APPROVAL','RETURNED'}:return set()
    return {code for code,data in route_for(row).items() if data.get('status')=='PENDING'}

def task_route_rows(task):
    if not task.key.startswith(('personnel-movement-batch:','personnel-movement-approval:')):return set()
    if task.key.startswith('personnel-movement-batch:'):
        rows=MovementReviewRequest.objects.filter(company=task.company,approval_batch=task.key.split(':',1)[1])
    else:rows=MovementReviewRequest.objects.filter(company=task.company,pk=task.key.rsplit(':',1)[1])
    return rows.select_related('construction_object','from_camp','to_camp')

def movement_scope(row):
    camp=row.to_camp if row.kind in {'ARRIVAL','TRANSFER'} else row.from_camp
    return {'construction_object':row.construction_object,'camp':camp}

def task_route_roles(task):
    result=set()
    for row in task_route_rows(task):
        if row.status in {'PENDING_APPROVAL','RETURNED'}:result|=active_route_roles(row)
    return result

def route_summary(row):
    route=route_for(row)
    return [{'code':code,'label':label,'status':route[code]['status'],'comment':route[code].get('comment',''),'actor':route[code].get('actor','')} for code,label in route_definition(row)]


def parallel_progress(steps):
    """Count only the parallel stages required by this employee's route."""
    required = [step for step in steps[3:] if step['status'] != 'SKIPPED']
    return sum(step['status'] == 'APPROVED' for step in required), len(required)


def is_dudinka_location(camp):
    """The Dudinka workflow is selected by location, not by a separate flag."""
    name=getattr(camp,'name',camp) or ''
    normalized=re.sub(r'[^0-9a-zа-я]+',' ',str(name).casefold().replace('ё','е')).strip()
    return normalized=='оп дудинка'

def movement_location(row):
    return row.to_camp if row.kind=='ARRIVAL' else row.from_camp

def travel_details_complete(row):
    required=(row.planning_position_name,row.position_name,row.construction_object_id,
              row.from_camp_id if row.kind!='ARRIVAL' else row.to_camp_id,row.movement_date,
              row.base_city,row.phone,row.request_number)
    if not is_dudinka_location(movement_location(row)):required+= (row.planned_hub_departure_date,row.hub_transport)
    return all(required) and (row.kind!='ARRIVAL' or bool(row.employment_kind))


def log(row,actor,action,comment=''):
    return MovementReviewEvent.objects.create(company=row.company,request=row,actor=actor,action=action,comment=comment.strip())

def validate_fact_day(day):
    if day>timezone.localdate():raise ValidationError('Фактическая дата не может быть в будущем.')


def set_pool_stage(row,stage):
    if not row.pool_candidate_id:return
    from .models import TalentPoolCandidate
    from .recruitment_models import POOL_UNAVAILABLE_STAGES
    pool=TalentPoolCandidate.objects.select_for_update().get(pk=row.pool_candidate_id,company=row.company)
    pool.stage=stage;pool.is_active=stage not in POOL_UNAVAILABLE_STAGES
    pool.save(update_fields=['stage','is_active','updated_at'])


def restore_recommendation(row):
    if row.recommendation_planned_on:
        camp_id=row.to_camp_id if row.kind=='ARRIVAL' else row.from_camp_id
        MovementRecommendationOverride.objects.filter(company=row.company,person=row.person,camp_id=camp_id,kind=row.kind,
            planned_on=row.recommendation_planned_on,action='EXCLUDE').delete()
    # A cancelled/rejected recruitment movement must release the candidate.
    # Keep the cancelled movement itself as history, but detach the reusable preparation.
    prep=ArrivalPreparation.objects.select_for_update().filter(movement_request=row,status='EXPECTED').select_related('candidate').first()
    if prep:
        prep.movement_request=None;prep.revision+=1;prep.save(update_fields=['movement_request','revision','updated_at'])
        candidate=prep.candidate
        if candidate.status=='TRANSFERRED':
            candidate.status='READY';candidate.revision+=1;candidate.save(update_fields=['status','revision','updated_at'])
            from .recruitment import sync_pool_candidate
            sync_pool_candidate(candidate)
    set_pool_stage(row,'READY')


def approval_task_key(row):
    return f'personnel-movement-batch:{row.approval_batch}' if row.approval_batch else f'personnel-movement-approval:{row.pk}'


def approval_rows(row):
    query=MovementReviewRequest.objects.filter(company=row.company)
    return query.filter(approval_batch=row.approval_batch) if row.approval_batch else query.filter(pk=row.pk)


def sync_approval_task(row,user=None):
    task=WorkTask.objects.filter(company=row.company,key=approval_task_key(row)).first()
    if not task:return None
    pending=approval_rows(row).filter(status__in=['PENDING_APPROVAL','RETURNED']).count()
    if pending:
        if task.status!='OPEN':task.status='OPEN';task.started_at=None;task.save(update_fields=['status','started_at','updated_at'])
    elif task.status=='OPEN':
        if approval_rows(row).exclude(status='CANCELLED').exists():state(task,'DONE',user,'Единый маршрут согласования завершён по всем сотрудникам.')
        else:state(task,'SUPERSEDED',user,'Все заявки сотрудников отменены.')
    if pending:
        pending_rows=list(approval_rows(row).filter(status__in=['PENDING_APPROVAL','RETURNED']).select_related(
            'person__employee__position','construction_object','from_camp','to_camp'))
        roles=set()
        for item in pending_rows:roles|=active_route_roles(item)
        target=next(iter(roles)) if len(roles)==1 else 'MOVEMENT_PARALLEL'
        from apps.accounts.approval_assignments import assignees
        from apps.accounts.models import ApprovalRouteAssignee, User
        stage_owners={}
        stage_instances={}
        for item in pending_rows:
            item_route=route_for(item)
            instance_id=item_route.get('_meta',{}).get('instance_id')
            for stage in active_route_roles(item):
                selected=item_route.get(stage,{}).get('assignees')
                owners=(list(User.objects.filter(company=row.company,is_active=True,archived_at__isnull=True,
                    pk__in=selected)) if selected is not None and selected else
                    assignees(row.company,'MOVEMENT',stage,stage,**movement_scope(item)))
                for owner in owners:
                    stage_owners[(stage,owner.pk)]=owner
                    if instance_id:
                        stage_instances.setdefault((stage,owner.pk),set()).add(instance_id)
        owners={owner.pk:owner for owner in stage_owners.values()}
        owner=next(iter(owners.values())) if target!='MOVEMENT_PARALLEL' and len(owners)==1 else None
        if task.target_role!=target or task.assigned_to_id!=(owner.pk if owner else None):
            task.target_role=target;task.assigned_to=owner;task.save(update_fields=['target_role','assigned_to','updated_at'])
        from apps.accounts.approval_mail import queue_task
        for (stage,_),stage_owner in stage_owners.items():
            queue_task(task,'MOVEMENT',stage,stage_owner)
            # One notice per approver, but every employee has their own route.
            ids=stage_instances.get((stage,stage_owner.pk),())
            ApprovalRouteAssignee.objects.filter(stage__instance__company=row.company,
                stage__instance__process='MOVEMENT',stage__instance_id__in=ids,
                stage__code=stage,user=stage_owner,is_active=True).exclude(task_id=task.pk).update(
                task_id=task.pk,updated_at=timezone.now())
    return task


@transaction.atomic
def cancel_request(user,row,reason,cancellation_kind='OTHER'):
    row=MovementReviewRequest.objects.select_for_update().get(pk=row.pk,company=user.company)
    role=role_code(user)
    if role not in {'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'}:raise PermissionDenied('Отмена заявки недоступна для вашей роли.')
    if role=='PERSONNEL_DISPATCHER' and row.has_approved_stage():
        raise ValidationError('Диспетчер может отменить заявку только до первого согласования.')
    if row.status=='OPEN' and row.approval_batch and ArrivalPreparation.objects.filter(movement_request=row).exists():
        raise ValidationError('Пакетный черновик отменяется целиком через форму пакета.')
    if row.status in {'AT_HUB','EN_ROUTE','COMPLETED','CANCELLED'} or row.event_id or row.hub_arrived_on:
        raise ValidationError('Заявку нельзя отменить после начала фактического маршрута или повторно.')
    reason=reason.strip()
    if not reason:raise ValidationError('Укажите причину отмены заявки.')
    kinds=dict(MovementReviewRequest.CANCELLATION_KINDS)
    if cancellation_kind not in kinds:raise ValidationError('Выберите вид причины отмены.')
    row.cancelled_from_status=row.status;row.cancelled_from_travel_status=row.travel_status
    row.status='CANCELLED';row.cancellation_kind=cancellation_kind;row.cancellation_reason=reason
    row.withholding_statement_required=cancellation_kind=='NO_SHOW_UNEXCUSED'
    row.withholding_statement_received_at=None;row.withholding_statement_received_by=None
    row.cancelled_by=user;row.cancelled_at=timezone.now();row.travel_status='Отменено'
    row.save(update_fields=['status','cancellation_kind','cancellation_reason','withholding_statement_required',
        'withholding_statement_received_at','withholding_statement_received_by','cancelled_from_status','cancelled_from_travel_status',
        'cancelled_by','cancelled_at','travel_status','updated_at'])
    from apps.accounts.approval_routes import cancel as cancel_approval_route
    cancel_approval_route(row, 'MOVEMENT', user, reason)
    restore_recommendation(row)
    comment=f'{kinds[cancellation_kind]}. {reason}'
    if row.withholding_statement_required:comment+=' Необходимо получить заявление на удержание при следующем заезде.'
    log(row,user,'Заявка отменена',comment)
    task=sync_approval_task(row,user)
    if not task and row.approval_batch and row.cancelled_from_status=='OPEN':
        # A separately confirmed sibling may have been waiting for this last draft.
        waiting=approval_rows(row).filter(status='PENDING_APPROVAL').order_by('pk').first()
        if waiting:create_approval(waiting)
    if task and not approval_rows(row).exclude(status='CANCELLED').exists() and task.status!='SUPERSEDED':state(task,'SUPERSEDED',user,reason)
    return row


def cancelled_restore_status(row):
    if row.cancelled_from_status in {'OPEN','PENDING_APPROVAL','RETURNED','PEREVAKHTA'}:
        return row.cancelled_from_status
    route=row.approval_route or {};states={data.get('status') for data in route.values()}
    if 'RETURNED' in states:return 'RETURNED'
    if states&{'PENDING','WAITING'}:return 'PENDING_APPROVAL'
    if row.approved_at or row.reviewed_at or row.source=='EXCEL':return 'PEREVAKHTA'
    return 'OPEN'


@transaction.atomic
def restore_cancelled_request(user,row,comment):
    row=MovementReviewRequest.objects.select_for_update().get(pk=row.pk,company=user.company)
    if role_code(user)!='ADMIN':raise PermissionDenied('Восстановление отменённой заявки доступно только администратору.')
    if row.status!='CANCELLED':raise ValidationError('Восстановить можно только отменённую заявку.')
    if row.event_id or row.hub_arrived_on or row.hub_departed_on or row.final_arrived_on:
        raise ValidationError('Нельзя восстановить заявку, по которой уже зафиксировано фактическое движение.')
    if row.pool_candidate_id:
        raise ValidationError('Заявка связана с подбором. Восстановите заезд из карточки кандидата.')
    comment=' '.join(comment.split())
    if not comment:raise ValidationError('Укажите комментарий к восстановлению заявки.')
    previous_reason=row.cancellation_reason;target_status=cancelled_restore_status(row)
    row.status=target_status;row.travel_status=row.cancelled_from_travel_status
    row.cancellation_kind='';row.cancellation_reason='';row.withholding_statement_required=False
    row.withholding_statement_received_at=None;row.withholding_statement_received_by=None;row.cancelled_by=None;row.cancelled_at=None
    row.cancelled_from_status='';row.cancelled_from_travel_status=''
    row.save(update_fields=['status','travel_status','cancellation_kind','cancellation_reason','withholding_statement_required',
        'withholding_statement_received_at','withholding_statement_received_by','cancelled_by','cancelled_at',
        'cancelled_from_status','cancelled_from_travel_status','updated_at'])
    from apps.accounts.approval_routes import reopen as reopen_approval_route
    reopen_approval_route(row, 'MOVEMENT', user, comment)
    if row.recommendation_planned_on:
        camp=row.to_camp if row.kind=='ARRIVAL' else row.from_camp
        MovementRecommendationOverride.objects.update_or_create(company=row.company,person=row.person,camp=camp,
            kind=row.kind,planned_on=row.recommendation_planned_on,
            defaults={'action':'EXCLUDE','recorded_by':user})
    log(row,user,'Отменённая заявка восстановлена',f'{comment}\nПричина предыдущей отмены: {previous_reason}')
    sync_approval_task(row,user)
    return row


def withholding_identity(row):
    identity=Q(person_id=row.person_id)
    if row.pool_candidate_id:identity|=Q(pool_candidate_id=row.pool_candidate_id)
    employee_id=row.person.employee_id if row.person_id else None
    if employee_id:identity|=Q(person__employee_id=employee_id)
    return identity


@transaction.atomic
def receive_withholding_statements(user,row):
    if role_code(user) not in {'ADMIN','HR_HEAD','PEREVAKHTA_SPECIALIST','PERSONNEL_SPECIALIST'}:
        raise PermissionDenied('Подтвердить получение заявления может специалист по перевахте или персоналу.')
    pending=MovementReviewRequest.objects.select_for_update().filter(withholding_identity(row),company=user.company,
        status='CANCELLED',withholding_statement_required=True,withholding_statement_received_at__isnull=True).exclude(pk=row.pk)
    request_ids=list(pending.values_list('pk',flat=True))
    if not request_ids:raise ValidationError('Нет неподтверждённых заявлений на удержание.')
    now=timezone.now();pending.update(withholding_statement_received_at=now,withholding_statement_received_by=user,updated_at=now)
    log(row,user,'Получено заявление на удержание',f'Закрыто предупреждений: {len(request_ids)}. Отменённые заявки: {", ".join(map(str,request_ids))}.')
    return len(request_ids)


@transaction.atomic
def delete_request(user,row):
    row=MovementReviewRequest.objects.select_for_update().get(pk=row.pk,company=user.company)
    if role_code(user)!='ADMIN':raise PermissionDenied('Безвозвратное удаление доступно только администратору.')
    if row.status!='CANCELLED':raise ValidationError('Сначала отмените заявку и укажите причину.')
    if row.event_id or row.hub_arrived_on or row.hub_departed_on or row.final_arrived_on:
        raise ValidationError('Нельзя удалить заявку, по которой уже зафиксировано фактическое движение.')
    if hasattr(row,'recruitment_arrival'):
        raise ValidationError('Нельзя удалить заявку, связанную с подбором. Оставьте её отменённой для сохранения истории.')
    task=WorkTask.objects.filter(company=row.company,key=approval_task_key(row)).first()
    row.delete()
    if task:
        remaining=MovementReviewRequest.objects.filter(company=task.company,approval_batch=row.approval_batch).exists() if row.approval_batch else False
        if remaining:sync_approval_task(MovementReviewRequest.objects.filter(company=task.company,approval_batch=row.approval_batch).first(),user)
        else:task.delete()


def start_movement_route(item, selections=None):
    """Start one new employee's route inside the submission transaction."""
    from apps.accounts.approval_routes import DEFAULT_STAGES, ensure_template, start
    from apps.accounts.approval_graphs import published_revision
    from apps.accounts.models import ApprovalAssignment
    # A company still on the original role-based workflow has no pools. Its
    # autogenerated v1 graph would skip every stage, leaving an unusable task.
    # Never use the legacy workflow for a configured pool or published change.
    if not selections and not ApprovalAssignment.objects.filter(company=item.company, process='MOVEMENT').exists():
        template = ensure_template(item.company, 'MOVEMENT', item.requested_by)
        revision = published_revision(template, item.requested_by)
        stages = list(template.stages.order_by('position', 'pk').values_list(
            'code', 'name', 'position', 'launch_mode', 'parallel_group', 'decision_rule',
            'is_required', 'is_active', 'camp_id', 'construction_object_id', 'lead_user_id'))
        defaults = [(*stage, True, None, None, None) for stage in DEFAULT_STAGES['MOVEMENT']]
        if revision.number == 1 and not revision.based_on_id and stages == defaults:
            item.approval_route = initial_route()
            item.approval_route['MECHANIZATION']['status'] = 'SKIPPED'
            item.save(update_fields=['approval_route', 'updated_at'])
            return
    instance = start(item, 'MOVEMENT', item.requested_by, selections, 1)
    route = initial_route()
    snapshot = {stage.code: stage for stage in instance.stages.prefetch_related('assignees')}
    snap_rows = {stage['code']: stage for stage in instance.snapshot.get('stages', [])}
    for code, data in route.items():
        source = snapshot.get(code)
        if not source:
            data['status'] = 'SKIPPED'
            continue
        data.update(status=source.status, assignees=[a.user_id for a in source.assignees.all() if a.is_active],
            pool=snap_rows.get(code, {}).get('pool', []), label=source.name,
            decision_rule=source.decision_rule, position=source.position)
    if not any(stage['status'] == 'PENDING' for stage in route.values()):
        raise ValidationError('Нет доступных этапов согласования. Проверьте маршрут и назначение согласующих.')
    route['_meta'] = {'instance_id': instance.pk, 'version': 2}
    item.approval_route = route
    item.save(update_fields=['approval_route', 'updated_at'])


@transaction.atomic
def create_approval(row, selections=None):
    """Start outstanding routes once and publish one task for the whole package."""
    if row.kind not in {'ARRIVAL','DEPARTURE','TRANSFER'} or row.source != 'DISPATCHER':
        return None
    rows = list(approval_rows(row).select_for_update().exclude(status='CANCELLED').select_related('person').order_by('pk'))
    pending = [item for item in rows if item.status == 'PENDING_APPROVAL']
    if not pending or any(item.status == 'OPEN' and not item.approved_at for item in rows):
        return None
    for item in pending:
        # Dispatcher submissions can append employees one at a time. Never
        # restart the first employee's round or overwrite a recorded decision.
        if not item.approval_route:
            start_movement_route(item, selections)

    row = pending[0]
    count = len(rows)
    names = '\n'.join(f'• {item.person.display_name}' for item in rows[:30])
    package = f'Пакет {str(row.approval_batch)[:8]} · ' if row.approval_batch else ''
    direction = {'ARRIVAL':'заезд','DEPARTURE':'выезд','TRANSFER':'перевод'}[row.kind]
    title = package + f'Согласовать {direction}: {count} ' + ('сотрудник' if count == 1 else 'сотрудников')
    camp = row.to_camp if row.kind in {'ARRIVAL','TRANSFER'} else row.from_camp
    services = dict.fromkeys(step['label'] for item in rows for step in route_summary(item)[3:]
                             if step['status'] != 'SKIPPED')
    service_summary = ('Службы по маршрутам сотрудников — ' + ', '.join(services) + '.'
                       if services else 'Параллельные согласования не требуются.')
    description = (f'{names}\nМестонахождение: {camp or "—"}\nПлановая дата: {row.movement_date:%d.%m.%Y}\n\n'
                   f'{service_summary}')
    task = ensure(row.company, approval_task_key(row), kind='APPROVAL', title=title, description=description,
        target_role='MOVEMENT_PARALLEL', created_by=row.requested_by, due_date=timezone.localdate()+timedelta(days=1),
        construction_object=row.construction_object)
    if task.title != title or task.description != description:
        task.title, task.description = title, description
        task.save(update_fields=['title','description','updated_at'])
    sync_approval_task(row)
    return task


@transaction.atomic
def decide(user,row,approved,comment='',sync_task=True,step=None):
    row=MovementReviewRequest.objects.select_for_update().get(pk=row.pk,company=user.company)
    actor_role=role_code(user);route=route_for(row);definition=route_definition(row)
    pending=active_route_roles(row)
    from apps.accounts.approval_assignments import authorized
    if step is not None:
        if step not in pending:raise PermissionDenied('Этот этап уже завершён или ещё не начался.')
        selected=route.get(step,{}).get('assignees')
        if actor_role!='ADMIN' and not authorized(user,'MOVEMENT',step,step,
                selected_user_ids=selected if selected else None,**movement_scope(row)):
            raise PermissionDenied('На этом этапе назначен другой согласующий.')
    elif actor_role!='ADMIN':
        # In a role-based route both alternatives may be available. Record
        # the site chief's vote against their own stage in that case.
        candidates=sorted(definition,key=lambda stage:stage[0]!=actor_role) if actor_role in FIRST_GATE else definition
        step=next((code for code,_ in candidates if code in pending and authorized(user,'MOVEMENT',code,code,
            selected_user_ids=route.get(code,{}).get('assignees') or None,**movement_scope(row))),None)
        if not step:raise PermissionDenied('Сейчас решение ожидается от другого участника маршрута.')
    if row.status not in {'PENDING_APPROVAL','RETURNED'}:raise ValidationError('Заявка уже обработана или находится на другом этапе.')
    if not approved and not comment.strip():raise ValidationError('При несогласовании укажите причину.')
    step=step or next((code for code,_ in definition if code in pending),None)
    if not step:raise ValidationError('В маршруте нет этапа, ожидающего решения.')
    if step=='PEREVAKHTA_SPECIALIST' and approved and not travel_details_complete(row):
        raise ValidationError('Сначала заполните обязательные первичные данные поездки. Только после этого можно запустить параллельные согласования.')
    route[step].update(status='APPROVED' if approved else 'CANCELLED',comment=comment.strip(),
        actor=user.full_name,at=timezone.now().isoformat())
    instance_id=(route.get('_meta') or {}).get('instance_id')
    instance=None
    if instance_id:
        from apps.accounts.models import ApprovalRouteInstance
        from apps.accounts.approval_routes import decision as unified_decision
        instance=ApprovalRouteInstance.objects.filter(pk=instance_id,company=row.company).first()
        if instance and instance.stages.filter(code=step).exists():
            unified_decision(instance,step,user,approved,comment)
            instance_stage=instance.stages.get(code=step)
            if approved and instance_stage.status=='PENDING':
                route[step].update(status='PENDING', actor='', at='', comment='')
                route[step]['assignees']=list(instance_stage.assignees.filter(
                    is_active=True,status='PENDING').values_list('user_id',flat=True))
                row.approval_route=route;row.save(update_fields=['approval_route','updated_at'])
                log(row,user,'Решение по этапу сохранено',f'{ROLE_LABELS[step]}: ожидаются остальные согласующие этапа.')
                if sync_task:sync_approval_task(row,user)
                return row
    terminal_rejection=not approved
    if approved and instance:
        # A graph can skip the parallel services. The specialist's vote is
        # still required if that stage was activated by the preceding vote.
        for code,status in instance.stages.values_list('code','status'):
            if code in route:
                route[code]['status']=status
    elif approved:
        if step in FIRST_GATE:
            for code in FIRST_GATE:
                if code!=step and route[code]['status'] in {'PENDING','WAITING'}:route[code]['status']='SKIPPED'
            route['PEREVAKHTA_SPECIALIST']['status']='PENDING'
        elif step=='PEREVAKHTA_SPECIALIST':
            for code in parallel_codes(row):
                if route[code]['status']=='WAITING':route[code]['status']='PENDING'
    elif step in FIRST_GATE:
        alternative=next(code for code in FIRST_GATE if code!=step)
        if route[alternative]['status'] in {'PENDING','WAITING'}:
            route[alternative]['status']='PENDING';terminal_rejection=False
    complete=approved and all(
        route[code]['status'] in {'APPROVED','SKIPPED'} or
        (code in FIRST_GATE and route[code]['status']=='CANCELLED' and
         any(route[other]['status']=='APPROVED' for other in FIRST_GATE))
        for code,_ in definition)
    row.status=('OPEN' if row.kind=='TRANSFER' else 'PEREVAKHTA') if complete else 'CANCELLED' if terminal_rejection else 'PENDING_APPROVAL'
    row.approval_route=route;row.approved_by=user if complete else None;row.approved_at=timezone.now() if complete else None;row.approval_comment=comment.strip()
    fields=['status','approval_route','approved_by','approved_at','approval_comment','updated_at']
    if terminal_rejection:
        role_label=ROLE_LABELS[step];actor=user.full_name or user.username
        row.cancellation_reason=f'Отменено согласующим: {role_label} — {actor}. Причина: {comment.strip()}'
        row.cancelled_by=user;row.cancelled_at=timezone.now();row.travel_status='Отменено согласующим'
        fields+=['cancellation_reason','cancelled_by','cancelled_at','travel_status']
    row.save(update_fields=fields)
    if complete and row.kind=='ARRIVAL':
        prep=ArrivalPreparation.objects.select_for_update().filter(movement_request=row,status='EXPECTED').select_related(
            'candidate__pool_candidate','candidate__request__construction_object').first()
        if prep:
            candidate=prep.candidate;candidate.status='ARRIVAL_APPROVED';candidate.revision+=1
            candidate.save(update_fields=['status','revision','updated_at'])
            from .recruitment import sync_pool_candidate
            sync_pool_candidate(candidate)
        set_pool_stage(row,'ARRIVAL_APPROVED')
    if terminal_rejection:restore_recommendation(row)
    action=('Согласовано: ' if approved else 'Отменено согласующим: ' if terminal_rejection else 'Не согласовано, ожидается альтернативное согласование: ')+ROLE_LABELS[step]
    log(row,user,action,comment)
    task=WorkTask.objects.filter(company=row.company,key=approval_task_key(row)).first()
    if task and sync_task:
        sync_approval_task(row,user)
    return row


@transaction.atomic
def decide_many(user,task,ids,approved,comment='',all_pending=False,comments=None):
    query=MovementReviewRequest.objects.select_for_update().filter(company=user.company,status__in=['PENDING_APPROVAL','RETURNED'])
    if task.key.startswith('personnel-movement-batch:'):
        query=query.filter(approval_batch=task.key.split(':',1)[1])
    elif task.key.startswith('personnel-movement-approval:'):
        query=query.filter(pk=task.key.rsplit(':',1)[1])
    else:raise ValidationError('Это не согласование заезда или выезда.')
    if not all_pending:
        selected={int(value) for value in ids if str(value).isdigit()}
        if not selected:raise ValidationError('Выберите хотя бы одного сотрудника.')
        query=query.filter(pk__in=selected)
    from apps.accounts.approval_assignments import authorized
    rows=[row for row in query.select_related('person__employee__position','construction_object','from_camp','to_camp').order_by('pk')
        if role_code(user)=='ADMIN' or any(authorized(user,'MOVEMENT',stage,stage,
            selected_user_ids=route_for(row).get(stage,{}).get('assignees') or None,**movement_scope(row))
            for stage in active_route_roles(row))]
    if not rows:raise ValidationError('Выбранные заявки уже обработаны или недоступны.')
    row_comments={}
    if not approved:
        if comments is None:
            if not comment.strip():raise ValidationError('При несогласовании укажите причину.')
            row_comments={row.pk:comment.strip() for row in rows}
        else:
            row_comments={row.pk:str(comments.get(str(row.pk),'')).strip() for row in rows}
            missing=[row.person.display_name for row in rows if not row_comments[row.pk]]
            if missing:raise ValidationError('Укажите отдельную причину несогласования для: '+', '.join(missing)+'.')
    for row in rows:decide(user,row,approved,row_comments.get(row.pk,''),sync_task=False)
    sync_approval_task(rows[0],user)
    event_comment=comment.strip() if approved or comments is None else '; '.join(
        f'{row.person.display_name}: {row_comments[row.pk]}' for row in rows)
    task_event(task,user,('Согласовано' if approved else 'Не согласовано')+f' сотрудников: {len(rows)}',event_comment[:8000])
    return len(rows)


@transaction.atomic
def resubmit(user,row):
    row=MovementReviewRequest.objects.select_for_update().get(pk=row.pk,company=user.company)
    if row.status!='RETURNED':raise ValidationError('На повторное согласование можно отправить только возвращённую заявку.')
    if role_code(user) not in {'ADMIN','PERSONNEL_DISPATCHER','HR_HEAD','PEREVAKHTA_SPECIALIST'}:raise PermissionDenied
    route=route_for(row)
    for code,data in route.items():
        if data.get('status')=='RETURNED':data['status']='PENDING'
    row.status='PENDING_APPROVAL';row.approval_route=route;row.approved_by=None;row.approved_at=None;row.approval_comment=''
    row.save(update_fields=['status','approval_route','approved_by','approved_at','approval_comment','updated_at'])
    task=WorkTask.objects.filter(company=row.company,key=approval_task_key(row)).first()
    if task:
        task.status='OPEN';task.started_at=None;task.save(update_fields=['status','started_at','updated_at']);task_event(task,user,'Повторно отправлено на согласование')
    else:create_approval(row)
    log(row,user,'Повторно отправлено только вернувшим согласующим')


@transaction.atomic
def arrive_hub(user,row,day):
    if role_code(user) not in {'ADMIN','HR_HEAD','PEREVAKHTA_SPECIALIST'}:raise PermissionDenied('Прибытие в ОП Дудинка фиксирует специалист перевахты.')
    row=MovementReviewRequest.objects.select_for_update().select_related('person','from_camp').get(pk=row.pk,company=user.company)
    if row.status!='PEREVAKHTA':raise ValidationError('Прибытие в ОП Дудинка фиксируется после согласования.')
    if not travel_details_complete(row):raise ValidationError('Сначала заполните обязательные данные поездки: город, телефон, номер заявки и обязательные даты.')
    if row.kind=='ARRIVAL' and not row.tickets_ready:raise ValidationError('Перед заездом в ОП Дудинка отметьте покупку билетов.')
    if row.kind=='DEPARTURE':
        stay=CampStay.objects.select_for_update().filter(company=row.company,person=row.person,camp=row.from_camp,cancelled_at=None,departed_on=None).order_by('-arrived_on').first()
        if not stay:raise ValidationError('У сотрудника нет открытого размещения в указанном местонахождении.')
        if day<stay.arrived_on:raise ValidationError('Дата прибытия в Дудинку не может быть раньше заезда в местонахождение.')
        stay.departed_on=day;stay.save(update_fields=['departed_on','updated_at'])
        row.event=HousingEvent.objects.create(company=row.company,person=row.person,date=day,kind='DEPARTURE',departure_destination=row.departure_destination,
            from_camp=row.from_camp,stay=stay,comment='Прибыл в ОП Дудинка. Фактический выезд из местонахождения.',recorded_by=user)
    row.hub_arrived_on=day;row.status='AT_HUB';row.travel_status='В ОП Дудинка'
    row.save(update_fields=['event','hub_arrived_on','status','travel_status','updated_at'])
    log(row,user,'Прибыл в ОП Дудинка','Зафиксирован фактический выезд из местонахождения.' if row.kind=='DEPARTURE' else 'Фактический заезд в местонахождение ещё не выполнен.')


@transaction.atomic
def update_hub(user,row,*,tickets_ready=False,ticket_cost=None,ticket_document=None,clearance_ready=False,clearance_document=None,planned_hub_arrival_date=None):
    if role_code(user) not in {'ADMIN','HR_HEAD','PEREVAKHTA_SPECIALIST'}:raise PermissionDenied('Билеты и документы оформляет специалист перевахты.')
    row=MovementReviewRequest.objects.select_for_update().get(pk=row.pk,company=user.company)
    buying_arrival_tickets=row.kind=='ARRIVAL' and row.status=='PEREVAKHTA'
    if row.status!='AT_HUB' and not buying_arrival_tickets:raise ValidationError('Документы и билеты оформляются на соответствующем этапе маршрута.')
    if buying_arrival_tickets and (clearance_ready or clearance_document):raise ValidationError('Наличие обходного листа подтверждается после прибытия сотрудника в ОП Дудинка.')
    if buying_arrival_tickets and not tickets_ready:raise ValidationError('Отметьте, что билеты приобретены.')
    if buying_arrival_tickets and not planned_hub_arrival_date:raise ValidationError('Укажите дату прибытия в ОП Дудинка по купленному билету.')
    fields=['updated_at']
    if buying_arrival_tickets and planned_hub_arrival_date:
        if row.movement_date!=planned_hub_arrival_date:
            previous=row.movement_date
            row.movement_date=planned_hub_arrival_date;fields.append('movement_date')
            log(row,user,'Изменена плановая дата прибытия в ОП Дудинка',f'{previous:%d.%m.%Y} → {planned_hub_arrival_date:%d.%m.%Y}')
    if tickets_ready and not row.tickets_ready:
        row.tickets_ready=True;row.tickets_ready_at=timezone.now();fields+=['tickets_ready','tickets_ready_at'];log(row,user,'Билеты приобретены')
    if ticket_cost is not None and row.ticket_cost!=ticket_cost:
        row.ticket_cost=ticket_cost;fields.append('ticket_cost');log(row,user,'Указана стоимость билета',f'{ticket_cost:.2f} руб.')
    if ticket_document:
        row.ticket_document=ticket_document;row.ticket_uploaded_at=timezone.now();fields+=['ticket_document','ticket_uploaded_at'];log(row,user,'Прикреплён файл билета',ticket_document.name)
    if (clearance_ready or clearance_document) and not row.clearance_ready:
        row.clearance_ready=True;fields.append('clearance_ready');log(row,user,'Обходной лист имеется')
    if clearance_document:
        row.clearance_document=clearance_document;row.clearance_uploaded_at=timezone.now();fields+=['clearance_document','clearance_uploaded_at'];log(row,user,'Прикреплён обходной лист',clearance_document.name)
    row.save(update_fields=fields)


@transaction.atomic
def register_new_employee(user,row,*,employee_number,position,schedule,phone):
    from apps.resources.models import Employee
    row=MovementReviewRequest.objects.select_for_update().select_related('person__employee').get(pk=row.pk,company=user.company)
    if role_code(user) not in {'ADMIN','HR_HEAD','PERSONNEL_SPECIALIST','PEREVAKHTA_SPECIALIST'}:raise PermissionDenied('Оформление нового сотрудника выполняет специалист по персоналу.')
    if row.kind!='ARRIVAL' or row.employment_kind!='NEW' or row.status!='AT_HUB':raise ValidationError('Оформление в ЗУП доступно после прибытия нового сотрудника в ОП Дудинка.')
    if row.person.employee_id:return row.person.employee
    number=employee_number.strip();phone=phone.strip()
    if not number:raise ValidationError('Укажите табельный номер ЗУП.')
    if Employee.objects.filter(company=row.company,employee_number=number).exists():raise ValidationError('Сотрудник с таким табельным номером уже существует.')
    if position.company_id!=row.company_id or schedule.company_id!=row.company_id or not schedule.is_active:raise ValidationError('Выберите должность и действующий график своей компании.')
    parts=row.person.display_name.split();last=parts[0] if parts else '';first=parts[1] if len(parts)>1 else '';middle=' '.join(parts[2:])
    if not last or not first:raise ValidationError('Для создания сотрудника должны быть указаны фамилия и имя.')
    employee=Employee.objects.create(company=row.company,last_name=last,first_name=first,middle_name=middle,
        employee_number=number,position=position,phone=phone,zup_card={'schedule':schedule.name,'provisional_zup':True})
    person=Person.objects.select_for_update().get(pk=row.person_id);person.employee=employee;person.employee_number=number;person.phone=phone
    person.save(update_fields=['employee','employee_number','phone','updated_at'])
    prep=getattr(row,'recruitment_arrival',None)
    if prep:
        prep.employee=employee;prep.revision+=1;prep.save(update_fields=['employee','revision','updated_at'])
    row.phone=phone;row.position_name=employee.display_position;row.save(update_fields=['phone','position_name','updated_at'])
    log(row,user,'Новый сотрудник оформлен в ЗУП',f'Табельный номер: {number}; должность: {position}; график: {schedule}; телефон: {phone}')
    return employee


@transaction.atomic
def leave_hub(user,row,day):
    if role_code(user) not in {'ADMIN','HR_HEAD','PEREVAKHTA_SPECIALIST'}:raise PermissionDenied('Выезд из ОП Дудинка фиксирует специалист перевахты.')
    row=MovementReviewRequest.objects.select_for_update().select_related('person__employee').get(pk=row.pk,company=user.company)
    if row.status!='AT_HUB':raise ValidationError('Выезд из Дудинки фиксируется только для сотрудника в ОП Дудинка.')
    if row.kind=='DEPARTURE' and row.hub_arrived_on and day<row.hub_arrived_on:
        raise ValidationError('Дата выезда из ОП Дудинка не может быть раньше прибытия в ОП.')
    if row.kind=='ARRIVAL' and row.employment_kind=='NEW' and not row.person.employee_id:raise ValidationError('Сначала завершите оформление нового сотрудника в ЗУП.')
    if not row.tickets_ready or not row.clearance_ready:raise ValidationError('Перед выездом должны быть оформлены билеты и подтверждено наличие обходного листа.')
    row.hub_departed_on=day;row.status='EN_ROUTE' if row.kind=='ARRIVAL' else 'COMPLETED';row.travel_status='В пути к местонахождению' if row.kind=='ARRIVAL' else 'Убыл из ОП Дудинка';row.reviewed_by=user;row.reviewed_at=timezone.now()
    row.save(update_fields=['hub_departed_on','status','travel_status','reviewed_by','reviewed_at','updated_at'])
    if row.departure_destination=='DISMISSAL' and row.person.employee_id:
        employee=row.person.employee;employee.is_active=False;employee.save(update_fields=['is_active','updated_at'])
    log(row,user,'Выехал из ОП Дудинка','Сотрудник направлен в местонахождение.' if row.kind=='ARRIVAL' else 'Заявка завершена. '+('Сотрудник уволен.' if row.departure_destination=='DISMISSAL' else 'Сотрудник переведён на межвахтовый отдых.'))


@transaction.atomic
def arrive_camp(user,row,day):
    if role_code(user) not in {'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'}:raise PermissionDenied('Прибытие в местонахождение фиксирует диспетчер по персоналу или специалист перевахты.')
    row=MovementReviewRequest.objects.select_for_update().select_related('person__employee','to_camp').get(pk=row.pk,company=user.company)
    if row.kind!='ARRIVAL' or row.status!='EN_ROUTE':raise ValidationError('Фактический заезд доступен после отправления сотрудника из ОП Дудинка.')
    from . import housing
    housing.move(user,'ARRIVAL',row.to_camp,day,[row.person],comment=f'Заявка на заезд №{row.pk}. Прибытие через ОП Дудинка.',allow_future=True)
    event=HousingEvent.objects.filter(company=row.company,person=row.person,kind='ARRIVAL',date=day,to_camp=row.to_camp).order_by('-pk').first()
    row.event=event;row.final_arrived_on=day;row.status='COMPLETED';row.travel_status='Прибыл в местонахождение';row.reviewed_by=user;row.reviewed_at=timezone.now()
    row.save(update_fields=['event','final_arrived_on','status','travel_status','reviewed_by','reviewed_at','updated_at'])
    prep=getattr(row,'recruitment_arrival',None)
    if prep:
        prep.actual_stay=event.stay;prep.status='ARRIVED';prep.revision+=1;prep.save(update_fields=['actual_stay','status','revision','updated_at'])
        from .recruitment import audit,touch,sync_auto_closure
        recruitment=prep.candidate.request
        arrived=ArrivalPreparation.objects.filter(candidate__request=recruitment,status='ARRIVED',actual_stay__isnull=False,
            actual_stay__cancelled_at__isnull=True).count()
        if arrived>=recruitment.quantity and not recruitment.completed_at:
            recruitment.completed_at=timezone.now();recruitment.save(update_fields=['completed_at','updated_at'])
        candidate=prep.candidate;candidate.status='ARRIVED';candidate.revision+=1
        candidate.save(update_fields=['status','revision','updated_at'])
        from .recruitment import sync_pool_candidate
        sync_pool_candidate(candidate)
        if not sync_auto_closure(user,recruitment):touch(recruitment)
        audit(user,recruitment,'Фактический заезд в местонахождение подтверждён.',prep.candidate)
    set_pool_stage(row,'ARRIVED')
    log(row,user,'Прибыл в местонахождение','Фактический заезд зафиксирован. Заявка завершена.')
