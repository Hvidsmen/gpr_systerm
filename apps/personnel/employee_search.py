import re

from django.db import connections
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from django.utils import timezone
from django import forms

from apps.resources.models import Employee
from core.permissions import ROLES, require_roles


@login_required
@require_GET
def search(request):
    """Small, company-scoped employee pages for remote form selects."""
    require_roles(request.user, ROLES)
    query = Employee.objects.filter(company=request.user.company).select_related('position')
    scope = request.GET.get('scope')
    search_text=request.GET.get('q', '').strip()
    movement_kind=''
    lodging_kind = ''
    lodging_camp_id = None
    lodging_residents = None
    if scope == 'movement':
        movement_kind = request.GET.get('kind', 'ARRIVAL')
        if movement_kind == 'ARRIVAL' and not search_text:
            query = query.filter(is_active=True)
        else:
            if movement_kind != 'ARRIVAL':
                from .housing import present_stays
                try:
                    day = forms.DateField().clean(request.GET.get('date')) or timezone.localdate()
                except forms.ValidationError:
                    day = timezone.localdate()
                present = present_stays(request.user.company, day)
                camp = request.GET.get('camp')
                if camp and camp.isdigit():
                    present = present.filter(camp_id=camp)
                query = query.filter(pk__in=present.values('person__employee_id'))
    elif scope == 'lodging':
        from .lodging import present
        lodging_kind = request.GET.get('kind', 'CHECKIN')
        lodging_residents = present(request.user.company)
        camp = request.GET.get('camp')
        if camp and camp.isdigit():
            lodging_camp_id = int(camp)
        if lodging_kind == 'CHECKIN':
            query = query.filter(is_active=True)
        else:
            # Active employees remain searchable so the form can explain that
            # they have not been lodged yet.  Archived employees are retained
            # only while they have an actual open accommodation record.
            query = query.filter(Q(is_active=True)|Q(pk__in=lodging_residents.values('employee_id')))
    elif request.GET.get('active', '1') != '0':
        query = query.filter(is_active=True)
    if scope == 'lodging':
        query = query.filter(
            Q(personnel_card__dispatcher_removed_at__isnull=True) |
            Q(pk__in=lodging_residents.values('employee_id'))
        )
    elif movement_kind == 'ARRIVAL' and search_text:
        # Dispatcher removal is independent of employment in ZUP. Keep removed
        # cards out of the default list, but allow an explicit arrival search.
        query = query.annotate(removed_at=F('personnel_card__dispatcher_removed_at'))
    elif scope != 'assignment':
        query = query.exclude(personnel_card__dispatcher_removed_at__isnull=False)
    position_id=request.GET.get('position','')
    position_name=' '.join(request.GET.get('position_name','').split())
    if position_id.isdigit():
        from apps.resources.models import Position
        selected=Position.objects.filter(company=request.user.company,pk=position_id).first()
        if selected:
            query=query.filter(Q(position=selected)|Q(zup_position_name__iexact=selected.name)|Q(zup_card__staffing_position__icontains=selected.name))
    elif position_name:
        query=query.filter(Q(position__name__icontains=position_name)|Q(zup_position_name__icontains=position_name)|Q(zup_card__staffing_position__icontains=position_name))
    fields = ('zup_full_name', 'last_name', 'first_name', 'middle_name', 'employee_number',
              'position__name', 'zup_position_name', 'zup_card__staffing_position')
    # SQLite LIKE ignores case only for ASCII. Its REGEXP uses Unicode matching.
    sqlite = connections[query.db].vendor == 'sqlite'
    for term in search_text.split()[:6]:
        lookup, value = ('iregex', re.escape(term)) if sqlite else ('icontains', term)
        matches = Q()
        for field in fields:
            matches |= Q(**{f'{field}__{lookup}': value})
        query = query.filter(matches)
    ordering = ['last_name', 'first_name', 'middle_name', 'employee_number', 'pk']
    if movement_kind == 'ARRIVAL' and search_text:
        ordering.insert(0, '-is_active')
    query = query.distinct().order_by(*ordering)
    page = Paginator(query, 50).get_page(request.GET.get('page'))
    resident_by_employee = {}
    if lodging_residents is not None:
        residents = lodging_residents.filter(
            employee_id__in=[employee.pk for employee in page.object_list]
        ).select_related('camp', 'bed__building').order_by('arrived_on', 'pk')
        for stay in residents:
            resident_by_employee.setdefault(stay.employee_id, stay)
    removed_present = set()
    removed_ids = [e.pk for e in page.object_list if getattr(e, 'removed_at', None) and e.is_active]
    if removed_ids:
        from .housing import present_stays
        try:
            day = forms.DateField(required=False).clean(request.GET.get('date')) or timezone.localdate()
        except forms.ValidationError:
            day = timezone.localdate()
        removed_present = set(present_stays(request.user.company, day).filter(
            person__employee_id__in=removed_ids,
        ).values_list('person__employee_id', flat=True))
    items = []
    for employee in page.object_list:
        label = employee.display_name
        if employee.employee_number:
            label += f' · № {employee.employee_number}'
        if employee.display_position:
            label += f' · {employee.display_position}'
        if not employee.is_active:
            label += ' · архивный в ЗУП'
        item = {'id': employee.pk, 'text': label}
        if scope == 'movement':
            item['phone'] = employee.phone or ''
        if scope == 'movement' and movement_kind == 'ARRIVAL' and not employee.is_active:
            item['text'] += ' · нельзя выбрать для заезда'
            item['disabled'] = True
        elif movement_kind == 'ARRIVAL' and search_text:
            if employee.pk in removed_present:
                item['text'] += ' · заезд уже зарегистрирован'
                item['disabled'] = True
            elif employee.removed_at:
                item['text'] += ' · карточка вернётся в диспетчерскую при фактическом заезде'
        resident = resident_by_employee.get(employee.pk)
        if lodging_kind == 'CHECKIN' and resident:
            item['text'] += f' · уже заселён: {resident.camp} · {resident.bed}'
            item['disabled'] = True
        elif lodging_kind and lodging_kind != 'CHECKIN' and resident is None:
            item['text'] += ' · ещё не заселён'
            item['disabled'] = True
        elif lodging_kind and lodging_kind != 'CHECKIN' and lodging_camp_id and resident.camp_id != lodging_camp_id:
            item['text'] += f' · заселён в другом местонахождении: {resident.camp} · {resident.bed}'
            item['disabled'] = True
        items.append(item)
    return JsonResponse({
        'items': items,
        'page': page.number,
        'pages': page.paginator.num_pages,
        'total': page.paginator.count,
        'has_next': page.has_next(),
    })
