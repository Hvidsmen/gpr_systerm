"""Matrix-controlled resource editing during collaborative GPR/SMG formation."""
from django.core.exceptions import PermissionDenied
from django.db.models import Q

from core.permissions import role_code,role_codes
from .models import DailySchedule,PlanFormationRule,PlanLaborGroupPermission


FORMATION_RESOURCE_ROLES={'MANAGER','SITE_CHIEF','TECH_HEAD','SBO_HEAD','RMM_SERVICE'}
ACTIONS={'add':'can_add','edit':'can_edit','delete':'can_delete'}


def formation_role(user,owner=None):
    # An explicit service assignment for this formation round is more precise
    # than the user's primary role (one employee may belong to several access
    # groups).  Use the task role so the matching matrix row controls both the
    # available resource kinds and the position groups.
    if owner is not None:
        from .preparation import record,required_service_roles,service_tasks
        preparation=record(owner)
        available=set(required_service_roles(owner)) & role_codes(user)
        if preparation and available:
            task=service_tasks(owner,preparation).filter(
                assigned_to=user,target_role__in=available,status__in=['OPEN','IN_REVIEW','DONE'],
            ).order_by('-pk').first()
            if task:return task.target_role
    primary=role_code(user)
    if primary in FORMATION_RESOURCE_ROLES:return primary
    if owner is not None:
        from .preparation import service_role
        service=service_role(user,owner)
        if service:return service
    inherited=[role for role in ('TECH_HEAD','SBO_HEAD','RMM_SERVICE') if role in role_codes(user)]
    return inherited[0] if len(inherited)==1 else primary


def process_code(owner):
    return 'SMG' if isinstance(owner,DailySchedule) else 'GPR'


def _configured(owner,role=None):
    rules=PlanFormationRule.objects.filter(company=owner.company,process=process_code(owner))
    return rules.filter(role_code=role).exists() if role else rules.exists()


def _legacy_group_ids(user,owner=None):
    role=formation_role(user,owner)
    if role not in {'TECH_HEAD','SBO_HEAD'}:return set()
    return set(PlanLaborGroupPermission.objects.filter(
        company=user.company,role_code=role,group__company=user.company
    ).values_list('group_id',flat=True))


def _legacy_allowed(user,owner,kind,brigade=None):
    role=formation_role(user,owner)
    if role in {'MANAGER','SITE_CHIEF'}:
        from .preparation import resource_editor_allowed
        return resource_editor_allowed(user,owner)
    if role=='TECH_HEAD' and kind in {'equipment','fuel'}:return True
    if role in {'TECH_HEAD','SBO_HEAD'} and kind=='labor':
        group_id=getattr(brigade,'group_id',None)
        return bool(group_id and group_id in _legacy_group_ids(user,owner))
    return False


def _rules(user,owner,kind,action):
    field=ACTIONS.get(action)
    if not field:return PlanFormationRule.objects.none()
    object_id=getattr(owner,'construction_object_id',None)
    return PlanFormationRule.objects.filter(
        company=user.company,process=process_code(owner),role_code=formation_role(user,owner),resource_kind=kind,
        **{field:True},
    ).filter(Q(construction_object__isnull=True)|Q(construction_object_id=object_id)).filter(
        Q(users__isnull=True)|Q(users=user)
    ).distinct()


def can_edit_resource(user,owner,kind,brigade=None,action='edit'):
    """Check one row and one action against the formation matrix."""
    if role_codes(user) & {'ADMIN','PLANNER'}:return True
    role=formation_role(user,owner)
    if role not in FORMATION_RESOURCE_ROLES or kind not in {'labor','equipment','fuel'}:return False
    if role in {'MANAGER','SITE_CHIEF'}:
        from .preparation import resource_editor_allowed
        if not resource_editor_allowed(user,owner):return False
    elif role in {'TECH_HEAD','SBO_HEAD','RMM_SERVICE'} and _configured(owner,role):
        from .preparation import service_editor_allowed
        if not service_editor_allowed(user,owner):return False
    if not _configured(owner,role):return _legacy_allowed(user,owner,kind,brigade)
    rules=_rules(user,owner,kind,action)
    if kind!='labor':return rules.filter(group__isnull=True,ungrouped_only=False).exists()
    group_id=getattr(brigade,'group_id',None)
    if group_id:
        return rules.filter(Q(group__isnull=True,ungrouped_only=False)|Q(group_id=group_id)).exists()
    return rules.filter(group__isnull=True).exists()


def can_edit_kind(user,owner,kind,action='edit'):
    """Check whether at least one row of a resource kind may be changed."""
    if role_codes(user) & {'ADMIN','PLANNER'}:return True
    role=formation_role(user,owner)
    if role not in FORMATION_RESOURCE_ROLES:return False
    if role in {'MANAGER','SITE_CHIEF'}:
        from .preparation import resource_editor_allowed
        if not resource_editor_allowed(user,owner):return False
    elif role in {'TECH_HEAD','SBO_HEAD','RMM_SERVICE'} and _configured(owner,role):
        from .preparation import service_editor_allowed
        if not service_editor_allowed(user,owner):return False
    if not _configured(owner,role):
        if kind=='labor':return role in {'MANAGER','SITE_CHIEF'} or bool(_legacy_group_ids(user,owner))
        return _legacy_allowed(user,owner,kind)
    return _rules(user,owner,kind,action).exists()


def can_edit_any_resource(user,owner,action='edit'):
    return any(can_edit_kind(user,owner,kind,action) for kind in ('labor','equipment','fuel'))


def allowed_group_ids(user,owner=None,action='edit'):
    """Return allowed labor groups; None means all groups."""
    if role_codes(user) & {'ADMIN','PLANNER'}:return None
    role=formation_role(user,owner)
    if owner is not None and role in {'TECH_HEAD','SBO_HEAD','RMM_SERVICE'} and _configured(owner,role):
        from .preparation import service_editor_allowed
        if not service_editor_allowed(user,owner):return set()
    if owner is None or not _configured(owner,role):
        if role in {'MANAGER','SITE_CHIEF'}:return None
        return _legacy_group_ids(user,owner)
    rules=_rules(user,owner,'labor',action)
    if rules.filter(group__isnull=True,ungrouped_only=False).exists():return None
    groups=set(rules.exclude(group__isnull=True).values_list('group_id',flat=True))
    if rules.filter(ungrouped_only=True).exists():groups.add(None)
    return groups


def entry_brigade(entry):
    if entry.kind!='labor':return None
    from apps.resources.models import Brigade
    row=next(iter(entry.rows or entry.original),{})
    return Brigade.objects.filter(company_id=entry.schedule.company_id,pk=row.get('brigade_id')).select_related('group').first()


def require_entry(user,entry,action='edit'):
    if not can_edit_resource(user,entry.schedule,entry.kind,entry_brigade(entry),action):
        raise PermissionDenied('Эта строка или действие не относятся к вашему разделу формирования плана.')


def require_month_row(user,owner,row,action='edit'):
    if not can_edit_resource(user,owner,row.kind,getattr(row,'brigade',None),action):
        raise PermissionDenied('Эта строка или действие не относятся к вашему разделу формирования плана.')


def configure_add_form(form,user,owner):
    kinds=[kind for kind in ('labor','equipment','fuel') if can_edit_kind(user,owner,kind,'add')]
    form.allowed_resource_kinds=frozenset(kinds)
    form.fields['kind'].choices=[choice for choice in form.fields['kind'].choices if choice[0] in kinds]
    if 'brigade' in form.fields and 'labor' in kinds:
        groups=allowed_group_ids(user,owner,'add')
        if groups is not None:
            grouped={group_id for group_id in groups if group_id is not None}
            scope=Q(group_id__in=grouped)
            if None in groups:scope|=Q(group__isnull=True)
            form.fields['brigade'].queryset=form.fields['brigade'].queryset.filter(scope)
    return form
