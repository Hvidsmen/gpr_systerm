from calendar import monthrange
from datetime import date

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe

from apps.accounts.models import ZupTimesheetEntry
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
    employees = Employee.objects.filter(company=company, pk__in=period.values('employee_id'))
    query = request.GET.get('q', '').strip()[:250]
    if query:
        employees = filtered_employees(employees, EmployeeFilterForm({'q': query, 'include_archived': True}))
    employees = employees.only('last_name', 'first_name', 'middle_name', 'zup_full_name',
                               'employee_number', 'zup_ref').order_by('last_name', 'first_name', 'middle_name', 'pk')
    page = Paginator(employees, 40).get_page(request.GET.get('page'))
    days = range(1, end.day + 1)
    rows = {person.pk: {'person': person, 'cells': [[] for _ in days], 'worked': 0, 'hours': 0}
            for person in page}
    for entry in period.filter(employee_id__in=rows.keys()).order_by('time_code', 'source_key'):
        row = rows[entry.employee_id]
        cell = row['cells'][entry.date.day - 1]
        if entry.is_present:
            row['hours'] += entry.hours
            if not any(item.is_present for item in cell):
                row['worked'] += 1
        cell.append(entry)
    return render(request, 'personnel/timesheets.html', {
        'month': start.isoformat()[:7], 'latest': latest, 'days': days, 'query': query,
        'rows': rows.values(), 'page': page,
    })
