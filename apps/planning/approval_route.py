"""Plan-local approval route chosen immediately before submission."""
from django.core.exceptions import PermissionDenied, ValidationError

from core.permissions import role_codes
from apps.accounts.approval_assignments import (
    PROCESS_STAGES, accepted_roles, assignees as default_assignees, eligible_users,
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


def _saved_ids(owner, stage_code):
    record = preparation.record(owner)
    if not record:
        return None
    value = (record.approval_route or {}).get(stage_code)
    if value is None:
        return None
    values = value if isinstance(value, list) else [value]
    return [int(pk) for pk in values if str(pk).isdigit()]


def assignees(owner, stage_code, expected_role=None):
    route_process = process(owner)
    label, default_role = PROCESS_STAGES[route_process][1][stage_code]
    expected_role = expected_role or default_role
    selected = _saved_ids(owner, stage_code)
    if selected is None:
        record = preparation.record(owner)
        if stage_code == 'PROJECT' and record and record.manager_id:
            allowed = accepted_roles(route_process, stage_code, expected_role)
            if not role_codes(record.manager).isdisjoint(allowed | {'ADMIN'}):
                return [record.manager]
        return default_assignees(owner.company, route_process, stage_code, expected_role,
            construction_object=owner.construction_object)
    allowed = accepted_roles(route_process, stage_code, expected_role)
    users = {user.pk: user for user in eligible_users(owner.company, allowed, include_admin=True).filter(pk__in=selected)}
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
    route_process = process(owner)
    editable = bool(user and can_edit(user, owner) and owner.status in {'DRAFT', 'REJECTED'})
    rows = []
    for code, (label, role) in PROCESS_STAGES[route_process][1].items():
        owners = assignees(owner, code, role)
        owner_ids = {person.pk for person in owners}
        choices = [
            {'user': person, 'selected': person.pk in owner_ids}
            for person in eligible_users(owner.company, accepted_roles(route_process, code, role), include_admin=True)
        ] if editable else []
        rows.append({
            'code': code, 'label': label, 'role': role, 'owner': owners[0] if owners else None,
            'owners': owners, 'missing': not owners, 'choices': choices, 'editable': editable,
        })
    return rows


def save_from_post(user, owner, data):
    if not can_edit(user, owner):
        raise PermissionDenied('Изменить маршрут согласования может планировщик или администратор.')
    route_process = process(owner)
    selected_route = {}
    for code, (label, role) in PROCESS_STAGES[route_process][1].items():
        values = data.getlist('approval_' + code) if hasattr(data, 'getlist') else data.get('approval_' + code, [])
        if not isinstance(values, list):
            values = [values]
        ids = []
        for value in values:
            if str(value).isdigit() and int(value) not in ids:
                ids.append(int(value))
        allowed_ids = set(eligible_users(owner.company,
            accepted_roles(route_process, code, role), include_admin=True).values_list('pk', flat=True))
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
