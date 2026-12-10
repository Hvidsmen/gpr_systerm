"""Estimator -> planner submission -> parallel departments -> CEO -> activation."""
from datetime import timedelta
from django.core.exceptions import ValidationError,PermissionDenied
from django.db import transaction
from django.utils import timezone
from core.permissions import require_roles,PLAN_ROLES,role_code,ESTIMATOR_HEAD,ESTIMATOR_ROLES
from apps.accounts.models import User
from .models import DailySchedule,DailyScheduleReview,DailyScheduleDecision,WorkTask
from . import estimate_review
from core.plan_approval import DEPARTMENTS,REQUIRED_SECTIONS,DEPARTMENT_ROLES,ROLE_SECTIONS,SECTION_ACTIONS,ACTION_ROLES

SECTIONS=[(section,label,role) for section,label,role,_ in DEPARTMENTS]


def requires_approval(schedule):
    from .preparation import record
    if record(schedule):return True
    from .daily_schedule import schedule_differences
    if not schedule.source_id:return True
    from .subobject_smg import parent_reference
    if parent_reference(schedule):return True
    return bool(schedule_differences(schedule))


def next_action(schedule):
    return 'Отправить дневной СМГ на согласование' if requires_approval(schedule) else 'Сохранить СМГ как оперативный план'


def planner(schedule,estimate):
    from .plan_ownership import responsible_planner
    assigned=responsible_planner(schedule)
    if assigned:return assigned
    candidates=[schedule.created_by,estimate.created_by]
    for role in ['PLANNER','ADMIN']:
        for candidate in candidates:
            if candidate and candidate.is_active and candidate.company_id==schedule.company_id and role_code(candidate)==role:return candidate
    return User.objects.filter(company_id=schedule.company_id,is_active=True,role__code='PLANNER').first()


def handoff(estimate):
    from .task_services import ensure,state,ACTIVE
    if not estimate.schedule_id:return
    schedule=estimate.schedule
    key=f'smg-submit:{schedule.pk}:{estimate.pk}'
    existing=WorkTask.objects.filter(company_id=estimate.company_id,key=key).first()
    current=schedule.status=='DRAFT' and schedule.estimate_reviews.order_by('-pk').values_list('pk',flat=True).first()==estimate.pk
    if current:
        assigned=planner(schedule,estimate)
        actor_id=estimate.events.filter(action='APPROVED').order_by('-pk').values_list('actor_id',flat=True).first() or estimate.assigned_to_id
        checked=estimate_review.check_valid(schedule,estimate)
        description=('Проверка цен завершена. ' if checked else 'Проверка цен выполняется параллельно. ')+('Планировщик или назначенный руководитель проверяет ресурсную часть и маршрут, затем запускает согласование. Финальное утверждение откроется после завершения проверки сметчика.')
        task=ensure(estimate.company,key,kind='SUBMISSION',title=next_action(schedule),description=description,assigned_to=assigned,target_role='' if assigned else 'PLANNER',created_by_id=actor_id,schedule=schedule,estimate=estimate,construction_object_id=schedule.construction_object_id,due_date=timezone.localdate()+timedelta(days=1))
        if task.description!=description:task.description=description;task.save(update_fields=['description'])
        if task.title!=next_action(schedule):task.title=next_action(schedule);task.save(update_fields=['title'])
        if task.status=='SUPERSEDED':state(task,'OPEN')
    elif existing and existing.status in ACTIVE:
        state(existing,'DONE' if schedule.status in {'SUBMITTED','APPROVED','APPLIED'} else 'SUPERSEDED',text='СМГ отправлен на согласование.' if schedule.status!='DRAFT' else 'Требуется актуальная проверка сметчика.')


def current(schedule):return schedule.approval_reviews.defer('snapshot').filter(number=schedule.approval_round).first()


def decided_sections(review):
    return set(review.decisions.filter(action__in=['APPROVE','REJECT']).values_list('section',flat=True)) if review else set()


def rejection_summary(review):
    rows=review.decisions.filter(action='REJECT').order_by('created_at','pk')
    labels={section:label for section,label,_ in SECTIONS}
    labels.update({'ESTIMATE':'Сметчик','CEO':'Генеральный директор','ADMIN':'Администратор'})
    return '; '.join(f'{labels.get(row.section,row.section)}: {row.comment}' for row in rows)


def route_sections(schedule):
    from apps.accounts.approval_routes import current_instance
    instance = current_instance(schedule, 'SMG')
    if not instance:
        return set(REQUIRED_SECTIONS)
    return set(instance.stages.exclude(status='SKIPPED').exclude(code='CEO').values_list('code', flat=True)) & set(REQUIRED_SECTIONS)


def sync(schedule):
    from .task_services import ensure,state,ACTIVE
    latest=schedule.estimate_reviews.select_related('created_by','assigned_to','schedule__source').defer('schedule__source__snapshot').order_by('-pk').first()
    for task in WorkTask.objects.filter(schedule=schedule,kind='SUBMISSION',key__startswith='smg-submit:',status__in=ACTIVE).exclude(estimate_id=latest.pk if latest else None):state(task,'SUPERSEDED',text='Проверка сметчика заменена.')
    if latest:handoff(latest)
    review=current(schedule)
    for task in WorkTask.objects.filter(schedule=schedule,schedule_review__isnull=False,status__in=ACTIVE):
        if not review or task.schedule_review_id!=review.pk or schedule.status not in {'SUBMITTED','APPROVED','APPLIED'}:state(task,'SUPERSEDED',text='Раунд согласования СМГ завершен или заменен.')
    if not review:return
    outcomes={d.section:d for d in review.decisions.filter(action__in=['APPROVE','REJECT'])}
    decisions={section:decision for section,decision in outcomes.items() if decision.action=='APPROVE'}
    required=route_sections(schedule)
    if schedule.status=='APPLIED':
        for task in WorkTask.objects.filter(schedule_review=review,kind='APPROVAL',status__in=ACTIVE):state(task,'DONE')
        key=f'smg-apply:{schedule.pk}:{review.number}'
        for task in WorkTask.objects.filter(company=schedule.company,key=key,status__in=ACTIVE):state(task,'DONE')
        return
    if schedule.status!='SUBMITTED':return
    checked=estimate_review.check_valid(schedule,latest)
    if not required<=decisions.keys() or not checked:
        reason='Требуется завершить проверку цен сметчиком.' if required<=decisions.keys() else 'Требуется согласование применимых служб маршрута.'
        for old in WorkTask.objects.filter(schedule_review=review,target_role='CEO',kind='APPROVAL',status__in=ACTIVE):state(old,'SUPERSEDED',text=reason)
    roles=list(SECTIONS)
    if required<=decisions.keys() and checked:roles.append(('CEO','Утверждение СМГ','CEO'))
    for section,label,role in roles:
        from .approval_route import assignees
        owners=assignees(schedule,section,role)
        base_key=f'smg-approval:{review.pk}:{section}';active_ids=[]
        for index,owner in enumerate(owners):
            key=base_key if index==0 else f'{base_key}:user:{owner.pk}'
            task=ensure(schedule.company,key,kind='APPROVAL',title=f'Согласовать дневной СМГ: {label}',
                assigned_to=owner,target_role=role,created_by=review.submitted_by,schedule=schedule,
                schedule_review=review,construction_object_id=schedule.construction_object_id,
                due_date=timezone.localdate()+timedelta(days=2))
            active_ids.append(task.pk)
            if task.status=='SUPERSEDED' and section not in outcomes:state(task,'OPEN')
            if task.status=='OPEN' and task.assigned_to_id!=owner.pk:
                task.assigned_to=owner;task.save(update_fields=['assigned_to'])
            if section in outcomes:
                outcome=outcomes[section]
                state(task,'DONE' if outcome.action=='APPROVE' else 'SUPERSEDED',outcome.actor,outcome.comment)
            if task.status=='OPEN':
                from apps.accounts.approval_mail import queue_task
                queue_task(task,'SMG',section,owner)
                from apps.accounts.approval_routes import current_instance,link_task
                instance=current_instance(schedule,'SMG')
                if instance:link_task(instance,section,owner,task)
        for stale in WorkTask.objects.filter(company=schedule.company,schedule_review=review,kind='APPROVAL',
                key__startswith=base_key,status__in=ACTIVE).exclude(pk__in=active_ids):
            state(stale,'SUPERSEDED',text='Согласующий этапа больше не назначен.')


@transaction.atomic
def transition(user,schedule,action,comment=''):
    from apps.projects.models import ConstructionObject
    scope=DailySchedule.objects.filter(pk=schedule.pk,company=user.company).values_list('construction_object_id',flat=True).get()
    ConstructionObject.objects.select_for_update().get(pk=scope,company=user.company)
    schedule=DailySchedule.objects.select_for_update().select_related('source').defer('source__snapshot').get(pk=schedule.pk,company=user.company)
    from core.permissions import require_planning_object
    require_planning_object(user,schedule.construction_object_id)
    role=role_code(user);review=current(schedule);round_returned=False
    if action=='submit':
        from .preparation import require_submission
        require_submission(user,schedule)
        from .approval_route import freeze
        freeze(schedule)
        if schedule.status!='DRAFT':raise ValidationError('На согласование отправляется только черновик СМГ.')
        if not requires_approval(schedule):raise ValidationError('Месячные итоги совпадают с ГПР: сохраните СМГ как оперативный план без нового согласования.')
        schedule.approval_round+=1
        review=DailyScheduleReview.objects.create(company=user.company,schedule=schedule,number=schedule.approval_round,fingerprint=estimate_review.signature(schedule),snapshot=list(schedule.entries.values('id','key','kind','label','metadata','original','rows','revision')),submitted_by=user)
        from apps.accounts.approval_routes import start as start_unified_route
        from .preparation import record as preparation_record
        saved_route=(preparation_record(schedule).approval_route or {})
        start_unified_route(schedule,'SMG',user,{code:(value if isinstance(value,list) else [value])
            for code,value in saved_route.items()},schedule.approval_round)
        schedule.status='SUBMITTED'
    else:
        section={**ROLE_SECTIONS,'CEO':'CEO','ESTIMATOR':'ESTIMATE',ESTIMATOR_HEAD:'ESTIMATE'}.get(role)
        if role=='ADMIN':section={**{a:s for s,a in SECTION_ACTIONS.items()},'approve':'CEO'}.get(action,'ADMIN')
        allowed={**{a:roles|{'ADMIN'} for a,roles in ACTION_ROLES.items()},'approve':{'CEO','ADMIN'},'reject':DEPARTMENT_ROLES|{'CEO','ADMIN'}|ESTIMATOR_ROLES}
        require_roles(user,allowed.get(action,set()))
        if role!='ADMIN' and section in {s for s,_,_ in SECTIONS}|{'CEO'}:
            from .approval_route import authorized
            expected=dict((s,r) for s,_,r in SECTIONS).get(section,'CEO')
            allowed=authorized(user,schedule,section,expected)
            if section=='PROJECT':
                from .approval_route import is_frozen
                if not is_frozen(schedule):
                    from .preparation import project_approver_allowed
                    allowed=allowed or project_approver_allowed(user,schedule)
            if not allowed:raise PermissionDenied('На этом этапе назначен другой согласующий.')
        late_estimator_reject=schedule.status=='APPROVED' and action=='reject' and role in ESTIMATOR_ROLES|{'ADMIN'}
        if (schedule.status!='SUBMITTED' and not late_estimator_reject) or not review:raise ValidationError('СМГ не находится на согласовании.')
        approved=set(review.decisions.filter(action='APPROVE').values_list('section',flat=True))
        decided=decided_sections(review)
        required=route_sections(schedule)
        if role=='CEO' and not required<=approved:raise ValidationError('Дождитесь согласования всех применимых служб маршрута.')
        if action=='reject':
            if schedule.status=='SUBMITTED' and role in DEPARTMENT_ROLES and section in decided:
                raise ValidationError('Ваш этап уже согласован. Отменить принятое решение и вернуть СМГ на доработку нельзя.')
            if role=='ESTIMATOR' and not schedule.estimate_reviews.filter(assigned_to=user,status='OPEN').exists():raise PermissionDenied
            if not comment.strip():raise ValidationError('Укажите причину возврата.')
            schedule.status='DRAFT'
        else:
            if review.fingerprint!=estimate_review.signature(schedule):raise ValidationError('СМГ изменился после отправки. Верните его на доработку.')
            if section in decided:raise ValidationError('Раздел уже согласован.')
            if action=='approve':
                if not required<=approved:raise ValidationError('Дождитесь согласования всех применимых служб маршрута.')
                if role!='ADMIN':estimate_review.require_approved(schedule)
                from .smg_variants import require_available
                require_available(schedule)
                schedule.status='APPROVED'
        round_returned=action=='reject'
        decision_action='REJECT' if action=='reject' else 'APPROVE'
        decision_actor=user
        decision_role=role
        from apps.accounts.approval_routes import current_instance,decision as unified_decision
        instance=current_instance(schedule,'SMG')
        if instance and instance.status=='ACTIVE' and instance.stages.filter(code=section,status='PENDING').exists():
            unified_decision(instance,section,user,action!='reject',comment)
            instance.refresh_from_db(fields=['status'])
            instance_stage=instance.stages.prefetch_related('assignees__user').get(code=section)
            if instance_stage.status=='PENDING':
                schedule.status='SUBMITTED'
                schedule.save(update_fields=['status','approval_round','updated_at'])
                sync(schedule)
                return schedule
            if instance_stage.status=='RETURNED':
                returned=list(instance_stage.assignees.filter(status='RETURNED').select_related('user'))
                if returned:
                    decision_actor=returned[0].user
                    decision_role=role_code(decision_actor)
                    comment='; '.join(row.comment for row in returned if row.comment)
                decision_action='REJECT'
            if instance.status=='ACTIVE':
                schedule.status='SUBMITTED';round_returned=False
            elif instance.status=='RETURNED':
                schedule.status='DRAFT';round_returned=True
        DailyScheduleDecision.objects.create(company=user.company,review=review,section=section,
            action=decision_action,actor=decision_actor,
            actor_name=decision_actor.get_full_name() or decision_actor.username,
            actor_role=decision_role,comment=comment)
        if round_returned:
            comment=rejection_summary(review)
            schedule.estimate_reviews.filter(status='APPROVED').update(status='REJECTED',fingerprint='',comment=comment)
    schedule.save(update_fields=['status','approval_round','updated_at'])
    if action=='approve':
        # Final approval is the lifecycle boundary: the approved SMG becomes
        # the operational plan immediately, without a separate apply task.
        from .daily_schedule import activate
        return activate(user,schedule)
    sync(schedule)
    if action=='submit':
        from .preparation import submitted
        submitted(schedule,user)
        from .task_services import state,ACTIVE
        for task in WorkTask.objects.filter(schedule=schedule,key__startswith='smg-repair:',status__in=ACTIVE):state(task,'DONE',user,'Исправленный СМГ отправлен на согласование.')
    if round_returned:
        from .task_services import ensure
        latest=schedule.estimate_reviews.order_by('-pk').first();assigned=planner(schedule,latest) if latest else schedule.created_by
        ensure(schedule.company,f'smg-repair:{schedule.pk}:{schedule.approval_round}',kind='MANUAL',title='Доработать дневной СМГ и повторно проверить у сметчика',description=comment,assigned_to=assigned,created_by=user,schedule=schedule,construction_object_id=schedule.construction_object_id)
    return schedule
