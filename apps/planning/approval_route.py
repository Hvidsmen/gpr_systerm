"""Plan-local approval route chosen immediately before submission."""
from django.core.exceptions import PermissionDenied, ValidationError

from core.permissions import role_codes
from apps.accounts.approval_availability import can_override
from apps.accounts.approval_assignments import (
    PROCESS_STAGES, accepted_roles, assignments as assignment_pool,
    assignees as default_assignees, eligible_users,
)
from .models import DailySchedule
from . import preparation


def process(owner):
    return 'SMG' if isinstance(owner, DailySchedule) else 'GPR'


def can_edit(user, owner):
    return user.company_id == owner.company_id and not role_codes(user).isdisjoint({'ADMIN', 'PLANNER'})


def is_frozen(owner):
    record = preparation.record(owner)
    return bool(record and record.approval_route)


def _record(owner):
    record = preparation.record(owner)
    if not record:
        raise ValidationError('Сначала передайте план участникам формирования.')
    return record


def configured_stages(owner):
    from apps.accounts.approval_routes import ensure_template, stage_applies
    route = ensure_template(owner.company, process(owner))
    definitions = PROCESS_STAGES[process(owner)][1]
    return [(stage.code, (stage.name, definitions[stage.code][1])) for stage in route.stages.filter(is_active=True)
        if stage.code in definitions and stage_applies(stage, owner)]


def _saved_ids(owner, stage_code):
    record = preparation.record(owner)
    if not record:
        return None
    value = (record.approval_route or {}).get(stage_code)
    if value is None:
        return None
    values = value if isinstance(value, list) else [value]
    return [int(pk) for pk in values if str(pk).isdigit()]


def pool(owner, stage_code, expected_role, *, include_all=False):
    route_process=process(owner)
    rows=assignment_pool(owner.company,route_process,stage_code,
        construction_object=owner.construction_object)
    people=[];seen=set()
    for row in rows:
        if row.user_id not in seen and row.user.is_active and not row.user.archived_at:
            people.append(row.user);seen.add(row.user_id)
    record=preparation.record(owner)
    if stage_code=='PROJECT' and record and record.manager_id and record.manager_id not in seen:
        allowed=accepted_roles(route_process,stage_code,expected_role)
        if not role_codes(record.manager).isdisjoint(allowed|{'ADMIN'}):people.insert(0,record.manager)
    if not people:
        # GPR/SMG historically used all active users of the stage roles as the
        # selectable pool.  An explicitly configured pool narrows that list;
        # without one we retain the existing matrix behaviour.
        people=list(eligible_users(owner.company,
            accepted_roles(route_process,stage_code,expected_role),include_admin=True))
    from apps.accounts.approval_availability import available_approvers
    return available_approvers(people, owner.company, include_all=include_all)


def assignees(owner, stage_code, expected_role=None):
    from apps.accounts.approval_routes import current_instance
    return _stage_owners(owner, stage_code, expected_role, current_instance(owner, process(owner)))


def _stage_owners(owner, stage_code, expected_role, instance):
    route_process = process(owner)
    label, default_role = PROCESS_STAGES[route_process][1][stage_code]
    expected_role = expected_role or default_role
    if instance:
        # current_instance prefetches stages, assignees and users in route order.
        stage = next((row for row in instance.stages.all() if row.code == stage_code), None)
        if not stage:
            return []
        rows = stage.assignees.all()
        if stage.status == 'PENDING':
            selected = [row for row in rows if row.is_active and row.status == 'PENDING']
        elif stage.status == 'APPROVED':
            selected = [row for row in rows if row.status == 'APPROVED']
        else:
            selected = [row for row in rows if row.is_active]
        return [row.user for row in selected if row.user.company_id == owner.company_id
                and row.user.is_active and row.user.archived_at is None]
    selected = _saved_ids(owner, stage_code)
    if selected is None:
        record = preparation.record(owner)
        if stage_code == 'PROJECT' and record and record.manager_id:
            allowed = accepted_roles(route_process, stage_code, expected_role)
            if not role_codes(record.manager).isdisjoint(allowed | {'ADMIN'}):
                return [record.manager]
        return default_assignees(owner.company, route_process, stage_code, expected_role,
            construction_object=owner.construction_object)
    users = {user.pk:user for user in pool(owner,stage_code,expected_role,include_all=True)}
    result = [users[pk] for pk in selected if pk in users]
    if len(result) != len(set(selected)):
        raise ValidationError(f'В маршруте этапа «{label}» указан недоступный сотрудник.')
    return result


def authorized(user, owner, stage_code, expected_role=None):
    if user.company_id != owner.company_id:
        return False
    if 'ADMIN' in role_codes(user):
        return True
    allowed = accepted_roles(process(owner), stage_code, expected_role)
    return user.pk in {person.pk for person in assignees(owner, stage_code, expected_role)} and not role_codes(user).isdisjoint(allowed)


def preview(owner, user=None):
    editable = bool(user and can_edit(user, owner) and owner.status in {'DRAFT', 'REJECTED'})
    from apps.accounts.approval_routes import current_instance, ensure_template, stage_pool
    instance = current_instance(owner, process(owner))
    templates = {stage.code: stage for stage in ensure_template(owner.company, process(owner)).stages.filter(is_active=True)}
    rows = []
    for code, (label, role) in configured_stages(owner):
        template = templates[code]
        automatic = template.decision_rule == 'LEAD_ONE' and owner.status in {'DRAFT', 'REJECTED'}
        manual = editable and can_override(user, owner.company)
        choices = []
        if owner.status in {'DRAFT', 'REJECTED'}:
            people = (stage_pool(template, owner, include_all=True)[0] if automatic
                      else pool(owner,code,role,include_all=True))
            available = [person for person in people if person.approval_available]
            if automatic:
                owners = available
            else:
                preferred = {person.pk for person in _stage_owners(owner,code,role,instance)}
                owners = [person for person in available if person.pk in preferred]
                if not owners and len(available) == 1:
                    owners = available
            owner_ids = {person.pk for person in owners}
            if editable and (not automatic or manual):
                choices = [{'user': person, 'selected': person.pk in owner_ids,
                            'disabled': not manual and not person.approval_available} for person in people]
        else:
            owners = _stage_owners(owner, code, role, instance)
            owner_ids = {person.pk for person in owners}
        rows.append({
            'code': code, 'label': label, 'role': role, 'owner': owners[0] if owners else None,
            'owners': owners, 'missing': not owners or (automatic and
                (template.lead_user_id not in owner_ids or len(owner_ids) < 2)),
            'choices': choices, 'editable': editable and (not automatic or manual),
            'lead_id': template.lead_user_id if automatic else None,
            'launch_label': template.get_launch_mode_display(),
            'decision_label': template.get_decision_rule_display(),
        })
    return rows


def save_from_post(user, owner, data):
    if not can_edit(user, owner):
        raise PermissionDenied('Изменить маршрут согласования может планировщик или администратор.')
    from apps.accounts.approval_routes import ensure_template, stage_pool
    automatic = {stage.code: stage for stage in ensure_template(owner.company, process(owner)).stages.filter(
        decision_rule='LEAD_ONE')}
    selected_route = {}
    for code, (label, role) in configured_stages(owner):
        values = data.getlist('approval_' + code) if hasattr(data, 'getlist') else data.get('approval_' + code, [])
        if not isinstance(values, list):
            values = [values]
        ids = []
        for value in values:
            if str(value).isdigit() and int(value) not in ids:
                ids.append(int(value))
        if code in automatic:
            people = stage_pool(automatic[code], owner, include_all=True)[0]
            ids = [p.pk for p in people if p.approval_available or (can_override(user, owner.company) and p.pk in ids)]
            if automatic[code].lead_user_id not in ids or len(ids) < 2:
                raise ValidationError(f'Этап «{label}». Нужны обязательный согласующий и ещё один участник.')
            selected_route[code] = ids
            continue
        allowed_ids = {person.pk for person in pool(owner,code,role,include_all=can_override(user, owner.company))}
        if not ids:
            raise ValidationError(f'Выберите согласующего для этапа «{label}».')
        if not set(ids) <= allowed_ids:
            raise ValidationError(f'Для этапа «{label}» выбран недоступный сотрудник.')
        selected_route[code] = ids
    record = _record(owner)
    record.approval_route = selected_route
    record.save(update_fields=['approval_route', 'updated_at'])
    return selected_route


def freeze(owner, user=None, data=None):
    # Only an explicit selection on this launch can override availability.
    if data and any(key.startswith('approval_') for key in data):
        return save_from_post(user, owner, data)
    record = _record(owner)
    route = {}
    for row in preview(owner):
        if row['missing']:
            raise ValidationError('Перед запуском назначьте согласующих: ' + row['label'] + '.')
        route[row['code']] = [person.pk for person in row['owners']]
    record.approval_route = route
    record.save(update_fields=['approval_route', 'updated_at'])
    return route
