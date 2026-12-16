"""Company-scoped, serialized decisions on immutable review rounds."""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from core.permissions import approval_role, require_global_action, role_code
from .approval_context import authorized_transition
from .models import GlobalPlanVersion, GlobalPlanReview, GlobalPlanDecision
from core.plan_approval import DEPARTMENTS as SECTIONS, REQUIRED_SECTIONS, DEPARTMENT_ROLES, ROLE_SECTIONS


def current_review(version):
    return version.review_rounds.filter(number=version.approval_round).first()


def approved_sections(review):
    return set(review.decisions.filter(action='APPROVE').values_list('section', flat=True)) if review else set()


def decided_sections(review):
    return set(review.decisions.filter(action__in=['APPROVE', 'REJECT']).values_list('section', flat=True)) if review else set()


def rejection_summary(review):
    rows = review.decisions.filter(action='REJECT').order_by('created_at', 'pk')
    return '; '.join(f'{row.get_section_display()}: {row.comment}' for row in rows)


def route_sections(review):
    if not review:
        return set(REQUIRED_SECTIONS)
    from apps.accounts.approval_routes import current_instance
    instance = current_instance(review.version, 'GPR')
    if not instance:
        return set(REQUIRED_SECTIONS)
    return set(instance.stages.exclude(status='SKIPPED').exclude(code='CEO').values_list('code', flat=True)) & set(REQUIRED_SECTIONS)


def ready(review):
    return route_sections(review) | {'ESTIMATE'} <= approved_sections(review)


def departments_ready(review):
    return route_sections(review) <= approved_sections(review)


def baseline_snapshot(version):
    from apps.resources.brigade_merge import normalize_resource_snapshot
    snapshot = version.baseline_review.snapshot if version.baseline_review_id else version.workspace.baseline_version.snapshot
    return normalize_resource_snapshot(snapshot, version.company)


@transaction.atomic
def transition(version, user, action, comment=''):
    require_global_action(user, action)
    version = GlobalPlanVersion.objects.select_for_update().get(pk=version.pk)
    if version.company_id != user.company_id:
        raise PermissionDenied('Версия другой компании.')
    if version.status == 'COMPLETED':
        raise ValidationError('План завершён. Изменение статуса запрещено.')
    comment = comment.strip()
    if len(comment) > 4000:
        raise ValidationError('Комментарий не должен превышать 4000 символов.')
    role = approval_role(user)
    review = current_review(version)
    section = ROLE_SECTIONS.get(role, 'CEO')
    if action in {s[3] for s in SECTIONS}:
        section = {a: s for s, _, _, a in SECTIONS}[action]
    if action in {s[3] for s in SECTIONS} | {'approve','reject'} and role!='ADMIN':
        from .approval_route import authorized
        expected=dict((s,r) for s,_,r,_ in SECTIONS).get(section,'CEO')
        allowed=authorized(user,version,section,expected)
        if section=='PROJECT':
            from .approval_route import is_frozen
            if not is_frozen(version):
                from .preparation import project_approver_allowed
                allowed=allowed or project_approver_allowed(user,version)
        if not allowed:raise PermissionDenied('На этом этапе назначен другой согласующий.')
    event = 'APPROVE'
    if action == 'submit':
        if version.status not in ['DRAFT', 'REJECTED']:
            raise ValidationError('На согласование отправляется только черновик или план на доработке.')
        from .preparation import require_submission
        require_submission(user,version)
        from .approval_route import freeze
        freeze(version)
        from .estimate_review import check_valid, signature
        submitted_fingerprint = signature(version)
        estimator_review = version.estimate_reviews.order_by('-pk').first()
        if not check_valid(version,estimator_review):estimator_review=None
        from .global_services import build_snapshot
        version.snapshot = build_snapshot(version)
        version.approval_round += 1
        review = GlobalPlanReview.objects.create(company=version.company, version=version,
            number=version.approval_round, snapshot=version.snapshot, submitted_by=user, input_fingerprint=submitted_fingerprint)
        from apps.accounts.approval_routes import start as start_unified_route
        from .preparation import record as preparation_record
        saved_route=(preparation_record(version).approval_route or {})
        start_unified_route(version,'GPR',user,{code:(value if isinstance(value,list) else [value])
            for code,value in saved_route.items()},version.approval_round)
        if estimator_review:
            approved_event=estimator_review.events.filter(action='APPROVED').select_related('actor').order_by('-pk').first()
            estimator_actor=approved_event.actor if approved_event else estimator_review.assigned_to
            GlobalPlanDecision.objects.create(company=version.company, review=review, section='ESTIMATE',
                action='APPROVE', actor=estimator_actor,
                actor_name=estimator_actor.get_full_name() or estimator_actor.username,
                actor_role=role_code(estimator_actor), comment=estimator_review.comment or 'Цены, названия и состав работ проверены.')
        version.status = 'SUBMITTED'
        version.approved_by = None
        version.approved_at = None
        version.comment = comment
        section, event = 'PLANNER', 'SUBMIT'
    elif not review:
        raise ValidationError('У плана отсутствует раунд согласования. Выполните миграции базы.')
    elif action in {s[3] for s in SECTIONS}:
        if version.status != 'SUBMITTED':
            raise ValidationError('Согласовать раздел можно только у отправленного плана.')
        if section in decided_sections(review):
            raise ValidationError('Раздел уже согласован в этом раунде.')
    elif action == 'approve':
        admin_override=role=='ADMIN' and departments_ready(review)
        if version.status != 'SUBMITTED' or not (ready(review) or admin_override):
            raise ValidationError('Требуются согласования всех профильных служб, включая Службу РММ и Службу СБО. Без проверки цен досрочно утвердить план может только администратор.')
        if not admin_override or 'ESTIMATE' in approved_sections(review):
            from .estimate_review import require_approved
            require_approved(version)
        version.status = 'APPROVED'
        version.approved_by = user
        version.approved_at = timezone.now()
    elif action == 'reject':
        if version.status == 'SUBMITTED' and role in DEPARTMENT_ROLES and ROLE_SECTIONS.get(role) in decided_sections(review):
            raise ValidationError('Ваш этап уже согласован. Отменить принятое решение и вернуть план на доработку нельзя.')
        permitted = version.status == 'SUBMITTED' and (role != 'CEO' or ready(review))
        permitted |= version.status == 'APPROVED' and role in {'CEO', 'ADMIN'}
        if not permitted:
            raise ValidationError('На этом этапе возврат на доработку недоступен.')
        if not comment:
            raise ValidationError('Укажите причину возврата на доработку.')
        event = 'REJECT'
        version.status = 'REJECTED'
        version.comment = comment
        version.approved_by = None
        version.approved_at = None
    elif action == 'complete':
        if version.status != 'APPROVED':
            raise ValidationError('Завершить можно только полностью согласованный план.')
        from .estimate_review import require_approved
        require_approved(version)
        event = 'COMPLETE'
        version.status = 'COMPLETED'
    else:
        raise ValidationError('Неизвестное действие согласования.')
    round_returned = False
    decision_actor = user
    decision_role = role
    if action not in {'submit','complete'}:
        from apps.accounts.approval_routes import current_instance,decision as unified_decision
        instance=current_instance(version,'GPR')
        if instance and instance.status=='ACTIVE' and instance.stages.filter(code=section,status='PENDING').exists():
            unified_decision(instance,section,user,action!='reject',comment)
            instance.refresh_from_db(fields=['status'])
            instance_stage=instance.stages.prefetch_related('assignees__user').get(code=section)
            if instance_stage.status=='PENDING':
                version.status='SUBMITTED';version.approved_by=None;version.approved_at=None
                with authorized_transition(version.pk):
                    version.save()
                from .task_services import sync_version
                sync_version(version)
                return version
            if instance_stage.status=='RETURNED':
                returned=list(instance_stage.assignees.filter(status='RETURNED').select_related('user'))
                if returned:
                    decision_actor=returned[0].user
                    decision_role=role_code(decision_actor)
                    comment='; '.join(row.comment for row in returned if row.comment)
                event='REJECT'
            if instance.status=='ACTIVE':
                version.status='SUBMITTED';version.approved_by=None;version.approved_at=None
            elif instance.status=='RETURNED':
                round_returned=True
                version.status='REJECTED';version.approved_by=None;version.approved_at=None
    GlobalPlanDecision.objects.create(company=version.company, review=review, section=section,
        action=event, actor=decision_actor, actor_name=decision_actor.get_full_name() or decision_actor.username,
        actor_role=decision_role, comment=comment)
    if round_returned:
        version.comment = rejection_summary(review)
    with authorized_transition(version.pk):
        version.save()
    from .task_services import sync_version,create_repair,state
    sync_version(version)
    if round_returned or action=='reject' and version.status=='REJECTED':
        create_repair(version,user,version.comment or comment)
    if action=='submit':
        from .preparation import submitted
        submitted(version,user)
        from .models import WorkTask
        for task in WorkTask.objects.filter(version=version,key__startswith='repair:',status__in=['OPEN','IN_REVIEW']):state(task,'DONE',user,'Исправленный план отправлен на новый раунд согласования.')
    return version


def panel(version, user):
    review = version.review_rounds.defer('snapshot').filter(number=version.approval_round).first()
    latest_rejection = GlobalPlanDecision.objects.filter(
        review__version=version, action='REJECT',
    ).select_related('actor').order_by('-created_at', '-pk').first()
    decisions = {}
    approved = set()
    estimator_decision = None
    if review:
        for decision in review.decisions.filter(action__in=['APPROVE', 'REJECT']).select_related('actor'):
            decisions.setdefault(decision.section, decision)
            if decision.action == 'APPROVE':
                approved.add(decision.section)
                if decision.section == 'ESTIMATE':
                    estimator_decision = decision
    decided = set(decisions)
    role = approval_role(user)
    submitted = version.status == 'SUBMITTED'
    from .approval_route import authorized,preview
    route=preview(version,user)
    route_by_section={row['code']:row for row in route}
    sections = []
    estimator_review=version.estimate_reviews.select_related('assigned_to').order_by('-pk').first()
    sections.append({'label':'Сметчик — цены работ','decision':estimator_decision,
                     'approved':bool(estimator_decision) and version.status not in {'DRAFT','REJECTED'},
                     'can_approve':False,'owners':[estimator_review.assigned_to] if estimator_review else []})
    applicable_sections=route_sections(review)
    for section, label, assigned, action in SECTIONS:
        if review and section not in applicable_sections:continue
        if section in {'SECURITY','SBO'} and version.status in {'APPROVED','COMPLETED'} and section not in approved:continue
        decision = decisions.get(section)
        allowed=submitted and authorized(user,version,section,assigned)
        if submitted and section=='PROJECT':
            from .approval_route import is_frozen
            if not is_frozen(version):
                from .preparation import project_approver_allowed
                allowed=allowed or project_approver_allowed(user,version)
        sections.append({'label': label, 'decision': decision,
                         'approved': section in approved and version.status not in ['DRAFT', 'REJECTED'],
                         'action': action, 'can_approve': submitted and allowed and section not in decided,
                         'owners':route_by_section.get(section,{}).get('owners',[])})
    profile_ready=applicable_sections <= approved
    approval_ready=profile_ready and 'ESTIMATE' in approved
    admin_price_override=submitted and role=='ADMIN' and profile_ready and not estimator_decision
    own_section=ROLE_SECTIONS.get(role)
    own_stage_open=bool(own_section and own_section not in decided)
    from apps.accounts.approval_routes import current_instance,route_block
    unified_instance=current_instance(version,'GPR')
    return {'legacy_review': bool(review and review.legacy_approved and version.status not in ['DRAFT', 'REJECTED']), 'approval_sections': sections, 'approval_ready': approval_ready,'department_approval_ready':profile_ready,'estimator_ready':bool(estimator_decision),
            'approval_route':route,'approval_route_ready':not any(row['missing'] for row in route),
            'approval_route_editable':any(row['editable'] for row in route),
            'can_final_approve': submitted and (authorized(user,version,'CEO','CEO') and approval_ready or admin_price_override),
            'admin_price_override':admin_price_override,
            'can_return': (submitted and (role=='ADMIN' or role in DEPARTMENT_ROLES and own_stage_open or role=='CEO' and approval_ready)) or version.status=='APPROVED' and role in {'CEO','ADMIN'},
            'can_complete': version.status == 'APPROVED' and role in {'CEO', 'ADMIN'} and bool(estimator_decision),
            'review_history': version.review_rounds.defer('snapshot').prefetch_related('decisions').order_by('-number'),
            'latest_rejection': latest_rejection,'unified_approval_instance':unified_instance,
            'unified_approval':route_block(version,'GPR',user)}
