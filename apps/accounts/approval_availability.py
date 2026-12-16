"""Availability for new routes, based on each employee's last three recorded dates."""
from datetime import timedelta

from django.db.models import F, Window
from django.db.models.functions import DenseRank
from django.utils import timezone

from core.permissions import role_codes

LOOKBACK_DAYS = 60


def timesheet_day():
    return timezone.localdate() - timedelta(days=1)


def _mark(code, name, present):
    code = code.strip().upper()
    text = name.casefold()
    if code in {'МВ', 'МВХ', 'МОВ'} or 'межвахт' in text:
        return 'межвахта'
    if code in {'Б', 'Т'} or any(word in text for word in ('больнич', 'нетрудоспособ', 'болез')):
        return 'больничный'
    if code in {'ОТ', 'ОД', 'ДО', 'ОЖ', 'Р'} or 'отпуск' in text:
        return 'отпуск'
    if present:
        return 'работал'
    if code == 'В' or 'выходн' in text or 'празднич' in text:
        return 'выходной'
    return 'нет отметки о работе'


def recent_attendance(company, employee_ids, day=None):
    from .models import ZupTimesheetEntry
    end = day or timesheet_day()
    records = {pk: {} for pk in employee_ids if pk}
    if not records:
        return {}
    rows = ZupTimesheetEntry.objects.filter(
        company=company, employee__company=company, employee_id__in=records.keys(),
        date__range=(end - timedelta(days=LOOKBACK_DAYS-1), end),
    ).annotate(day_number=Window(DenseRank(), partition_by='employee_id', order_by=F('date').desc())
    ).filter(day_number__lte=3).order_by('employee_id', '-date', 'pk')
    for pk, date, code, name, present in rows.values_list('employee_id', 'date', 'time_code', 'time_name', 'is_present'):
        records[pk].setdefault(date, []).append(_mark(code, name, present))

    result = {}
    for pk, dates in records.items():
        # A weekend alone does not interrupt work or terminate an absence.
        history = []
        for date, marks in dates.items():
            mark = next((value for value in marks if value in ('отпуск', 'больничный', 'межвахта')), None)
            if not mark:
                mark = 'работал' if 'работал' in marks else next((v for v in marks if v != 'выходной'), 'выходной')
            history.append((date, mark))
        decisive = next((item for item in history if item[1] != 'выходной'), None)
        if decisive:
            date, mark = decisive
            label = f'{mark} {date:%d.%m.%Y}'
            if history[0][0] != date:
                label += f' · выходной {history[0][0]:%d.%m.%Y}'
        elif history:
            label = f'только выходные · {history[0][0]:%d.%m.%Y}'
        else:
            label = 'нет записей за 60 дней'
        result[pk] = (bool(decisive and decisive[1] == 'работал'), label)
    return result


def can_override(user, company):
    return bool(user and user.company_id == company.pk and 'ADMIN' in role_codes(user))


def available_approvers(users, company, *, day=None, include_all=False):
    people = list(users)
    state = recent_attendance(company, (u.timesheet_employee_id for u in people), day)
    for user in people:
        # Keep legacy pools operational until employee links are configured.
        user.approval_available, user.approval_note = state.get(
            user.timesheet_employee_id, (not state, 'нет связи с ЗУП'))
        if not user.timesheet_employee_id or user.approval_note.startswith('нет записей'):
            user.approval_note = '🟠 ' + user.approval_note
        else:
            user.approval_note = ('🟢 ' if user.approval_available else '🔴 ') + user.approval_note
    return [user for user in people if include_all or user.approval_available]


def personnel_choices(request, stage, members):
    users = {row.user_id: row.user for row in members if row.user.is_active and not row.user.archived_at
             and row.user.company_id == request.user.company_id}
    people = available_approvers(users.values(), request.user.company, include_all=True)
    manual = can_override(request.user, request.user.company)
    available = {u.pk for u in people if u.approval_available}
    selected = {row.user_id for row in members if row.is_default} & available
    if stage.decision_rule == 'LEAD_ONE' or not selected and len(available) == 1:
        selected = available
    if request.method == 'POST':
        selected = {int(v) for v in request.POST.getlist('approval_' + stage.code) if v.isdecimal()}
    return [{'user': u, 'selected': u.pk in selected and (manual or u.approval_available),
             'disabled': not manual and not u.approval_available} for u in people]
