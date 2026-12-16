from calendar import monthrange
from datetime import date

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Exists, Max, OuterRef
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe

from apps.accounts.approval_availability import timesheet_day
from apps.accounts.models import OneCDiagnosticRun, User, ZupTimesheetEntry
from apps.accounts.one_c_timesheets import attendance_state
from apps.resources.employee_filters import EmployeeFilterForm, filtered_employees
from apps.resources.models import Employee


@login_required
@require_safe
def timesheets(request):
    company = request.user.company
    entries = ZupTimesheetEntry.objects.filter(company=company, employee__company=company)
    latest = entries.order_by('-date').values_list('date', flat=True).first()
    try:
        start = date.fromisoformat(request.GET.get('month', '') + '-01')
    except ValueError:
        start = (latest or timezone.localdate()).replace(day=1)
    end = start.replace(day=monthrange(start.year, start.month)[1])
    period = entries.filter(date__range=(start, end))
    directory = Employee.objects.filter(company=company)
    has_entries = Exists(period.filter(employee_id=OuterRef('pk')))
    missing = directory.filter(is_active=True).exclude(zup_ref='').filter(~has_entries)
    missing_only = request.GET.get('missing') == '1'
    employees = missing if missing_only else directory
    query = request.GET.get('q', '').strip()[:250]
    if query:
        employees = filtered_employees(employees, EmployeeFilterForm({'q': query, 'include_archived': True}))
    elif not missing_only:
        employees = employees.filter(has_entries)
    employees = employees.annotate(has_entries=has_entries).order_by('-has_entries',
        'last_name', 'first_name', 'middle_name', 'pk')
    employees = employees.only('last_name', 'first_name', 'middle_name', 'zup_full_name',
                               'employee_number', 'zup_ref', 'is_active')
    page = Paginator(employees, 40).get_page(request.GET.get('page'))
    days = range(1, end.day + 1)
    rows = {person.pk: {'person': person, 'cells': [[] for _ in days], 'worked': 0, 'hours': 0}
            for person in page}
    empty_ids = [pk for pk, row in rows.items() if not row['person'].has_entries]
    for item in entries.filter(employee_id__in=empty_ids).order_by().values('employee_id').annotate(last=Max('date')):
        rows[item['employee_id']]['last'] = item['last']
    for entry in period.filter(employee_id__in=rows.keys()).order_by('time_code', 'source_key'):
        row = rows[entry.employee_id]
        cell = row['cells'][entry.date.day - 1]
        if entry.is_present:
            row['hours'] += entry.hours
            if not any(item.is_present for item in cell):
                row['worked'] += 1
        cell.append(entry)
    if query and rows:
        day = timesheet_day()
        state = attendance_state(company, day, rows.keys())
        linked = set(User.objects.filter(company=company, timesheet_employee_id__in=rows.keys())
                     .values_list('timesheet_employee_id', flat=True))
        for pk, row in rows.items():
            if not state['loaded']:
                mark = 'загрузка за день не подтверждена'
            elif pk in state['present']:
                mark = 'есть отметка о работе'
            elif pk in state['recorded']:
                mark = 'есть запись без отметки о работе'
            else:
                mark = 'нет записи'
            row['approval_note'] = f'Для подбора согласующих проверяется {day:%d.%m.%Y} — {mark}.'
            if pk not in linked:
                row['approval_note'] += ' Нет связи с учётной записью портала.'
    # Report the actual import interval. Its unmatched count covers the whole run.
    run = OneCDiagnosticRun.objects.filter(
        connection__company=company, status='DONE', report__timesheets_import=True,
        report__from_date__lte=end.isoformat(), report__to_date__gte=start.isoformat(),
    ).order_by('-finished_at', '-created_at').values_list('report', flat=True).first()
    return render(request, 'personnel/timesheets.html', {
        'month': start.isoformat()[:7], 'latest': latest, 'days': days, 'query': query,
        'rows': rows.values(), 'page': page, 'missing_only': missing_only,
        'missing_count': missing.count(), 'import_result': (run or {}).get('timesheets_result'),
    })
