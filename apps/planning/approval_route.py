"""Plan-local approval route chosen immediately before submission."""
from django.core.exceptions import PermissionDenied, ValidationError

from core.permissions import role_codes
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
    return [(stage.code, definitions[stage.code]) for stage in route.stages.filter(is_active=True)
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


def pool(owner, stage_code, expected_role):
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
    return available_approvers(people, owner.company)


def assignees(owner, stage_code, expected_role=None):
    route_process = process(owner)
    label, default_role = PROCESS_STAGES[route_process][1][stage_code]
    expected_role = expected_role or default_role
    from apps.accounts.approval_routes import current_instance
    instance = current_instance(owner, route_process)
    if instance:
        instance_stage = instance.stages.filter(code=stage_code).first()
        if instance_stage:
            if instance_stage.status == 'PENDING':
                instance_selected = list(instance_stage.assignees.filter(
                    is_active=True, status='PENDING').values_list('user_id', flat=True))
            elif instance_stage.status == 'APPROVED':
                instance_selected = list(instance_stage.assignees.filter(
                    status='APPROVED').values_list('user_id', flat=True))
            else:
                instance_selected = list(instance_stage.assignees.filter(
                    is_active=True).values_list('user_id', flat=True))
            from apps.accounts.models import User
            users = {user.pk: user for user in User.objects.filter(company=owner.company, pk__in=instance_selected,
                is_active=True, archived_at__isnull=True)}
            return [users[pk] for pk in instance_selected if pk in users]
        return []
    selected = _saved_ids(owner, stage_code)
    if selected is None:
        record = preparation.record(owner)
        if stage_code == 'PROJECT' and record and record.manager_id:
            allowed = accepted_roles(route_process, stage_code, expected_role)
            if not role_codes(record.manager).isdisjoint(allowed | {'ADMIN'}):
                return [record.manager]
        return default_assignees(owner.company, route_process, stage_code, expected_role,
            construction_object=owner.construction_object)
    users = {user.pk:user for user in pool(owner,stage_code,expected_role)}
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
    from apps.accounts.approval_routes import ensure_template, stage_pool
    templates = {stage.code: stage for stage in ensure_template(owner.company, process(owner)).stages.filter(is_active=True)}
    rows = []
    for code, (label, role) in configured_stages(owner):
        template = templates[code]
        automatic = template.decision_rule == 'LEAD_ONE' and owner.status in {'DRAFT', 'REJECTED'}
        owners = stage_pool(template, owner)[0] if automatic else assignees(owner, code, role)
        owner_ids = {person.pk for person in owners}
        choices = [
            {'user': person, 'selected': person.pk in owner_ids}
            for person in pool(owner,code,role)
        ] if editable and not automatic else []
        rows.append({
            'code': code, 'label': label, 'role': role, 'owner': owners[0] if owners else None,
            'owners': owners, 'missing': not owners or (automatic and
                (template.lead_user_id not in owner_ids or len(owner_ids) < 2)),
            'choices': choices, 'editable': editable and not automatic,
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
            ids = [person.pk for person in stage_pool(automatic[code], owner)[0]]
            if automatic[code].lead_user_id not in ids or len(ids) < 2:
                raise ValidationError(f'Этап «{label}». Нужны обязательный согласующий и ещё один участник.')
            selected_route[code] = ids
            continue
        allowed_ids = {person.pk for person in pool(owner,code,role)}
        if not ids:
            raise ValidationError(f'Выберите согласующего для этапа «{label}».')
        if not set(ids) <= allowed_ids:
            raise ValidationError(f'Для этапа «{label}» выбран недоступный сотрудник.')
        selected_route[code] = ids
    record = _record(owner)
    record.approval_route = selected_route
    record.save(update_fields=['approval_route', 'updated_at'])
    return selected_route


def freeze(owner):
    record = _record(owner)
    if not record.approval_route:
        route = {}
        for row in preview(owner):
            if row['missing']:
                raise ValidationError('Перед запуском назначьте согласующих: ' + row['label'] + '.')
            route[row['code']] = [person.pk for person in row['owners']]
        record.approval_route = route
        record.save(update_fields=['approval_route', 'updated_at'])
    missing = [row['label'] for row in preview(owner) if row['missing']]
    if missing:
        raise ValidationError('Перед запуском назначьте согласующих: ' + ', '.join(missing) + '.')
    return record.approval_route
