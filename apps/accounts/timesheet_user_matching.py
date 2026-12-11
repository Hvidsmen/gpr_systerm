from collections import Counter, defaultdict
from dataclasses import dataclass
import unicodedata

from django.db import transaction

from apps.audit.models import AuditLog
from apps.resources.models import Employee

from .models import User


@dataclass
class TimesheetUserMatch:
    user: User
    status: str
    message: str
    employee: Employee | None = None


def normalize_full_name(value):
    value = unicodedata.normalize('NFKC', value or '').casefold().replace('ё', 'е')
    return ' '.join(value.split())


def user_full_name(user):
    return ' '.join(part.strip() for part in (user.last_name, user.first_name) if part and part.strip())


def employee_full_name(employee):
    return employee.zup_full_name or ' '.join(
        part.strip() for part in (employee.last_name, employee.first_name, employee.middle_name)
        if part and part.strip()
    )


def _build_matches(users, employees, linked_employee_users=None):
    users = list(users)
    employees = list(employees)
    users_by_name = defaultdict(list)
    employees_by_name = defaultdict(list)
    linked_employee_ids = {
        user.timesheet_employee_id: user
        for user in (linked_employee_users if linked_employee_users is not None else users)
        if user.timesheet_employee_id
    }

    for user in users:
        key = normalize_full_name(user_full_name(user))
        if key:
            users_by_name[key].append(user)
    for employee in employees:
        key = normalize_full_name(employee_full_name(employee))
        if key:
            employees_by_name[key].append(employee)

    rows = {}
    for user in users:
        if user.timesheet_employee_id:
            employee = user.timesheet_employee
            number = f' · табельный № {employee.employee_number}' if employee.employee_number else ''
            rows[user.pk] = TimesheetUserMatch(
                user, 'linked', f'Связан: {employee.display_name}{number}', employee,
            )
            continue
        if not user.last_name.strip() or not user.first_name.strip():
            rows[user.pk] = TimesheetUserMatch(
                user, 'incomplete', 'ФИО пользователя заполнено не полностью.',
            )
            continue
        key = normalize_full_name(user_full_name(user))
        if len(users_by_name[key]) > 1:
            rows[user.pk] = TimesheetUserMatch(
                user, 'duplicate_users', 'Несколько пользователей портала с таким ФИО.',
            )
            continue
        matches = employees_by_name.get(key, [])
        if not matches:
            rows[user.pk] = TimesheetUserMatch(
                user, 'not_found', 'Точное ФИО не найдено среди сотрудников ЗУП.',
            )
            continue
        if len(matches) > 1:
            rows[user.pk] = TimesheetUserMatch(
                user, 'ambiguous', 'В ЗУП найдено несколько сотрудников с таким ФИО.',
            )
            continue
        employee = matches[0]
        if employee.pk in linked_employee_ids:
            owner = linked_employee_ids[employee.pk]
            rows[user.pk] = TimesheetUserMatch(
                user, 'already_linked', f'Сотрудник ЗУП уже связан с пользователем {owner.full_name}.', employee,
            )
            continue
        rows[user.pk] = TimesheetUserMatch(
            user, 'ready', f'Найдено однозначное совпадение: {employee.display_name}.', employee,
        )
    return rows


def matches_for_company(company, lock=False):
    users = User.objects.filter(company=company, archived_at__isnull=True).select_related('timesheet_employee')
    employees = Employee.objects.filter(company=company, is_active=True).order_by('pk')
    linked_users = User.objects.filter(
        company=company, timesheet_employee__isnull=False,
    ).select_related('timesheet_employee')
    if lock:
        users = users.select_for_update()
        employees = employees.select_for_update()
        linked_users = linked_users.select_for_update()
    return _build_matches(users, employees, linked_users)


def match_summary(matches):
    counts = Counter(row.status for row in matches.values())
    return {
        'linked': counts['linked'],
        'ready': counts['ready'],
        'not_found': counts['not_found'],
        'review': sum(counts[status] for status in (
            'incomplete', 'duplicate_users', 'ambiguous', 'already_linked',
        )),
    }


@transaction.atomic
def auto_link_timesheet_users(company, actor):
    matches = matches_for_company(company, lock=True)
    linked = 0
    for row in matches.values():
        if row.status != 'ready':
            continue
        row.user.timesheet_employee = row.employee
        row.user.save(update_fields=['timesheet_employee'])
        AuditLog.objects.create(
            user=actor,
            action='UPDATE',
            entity_type='accounts.user',
            entity_id=str(row.user.pk),
            old_value={'timesheet_employee_id': None},
            new_value={
                'timesheet_employee_id': row.employee.pk,
                'employee_name': row.employee.display_name,
            },
            comment='Автоматическое сопоставление пользователя с сотрудником ЗУП по однозначному ФИО',
        )
        linked += 1
    refreshed = matches_for_company(company)
    return linked, refreshed, match_summary(refreshed)
