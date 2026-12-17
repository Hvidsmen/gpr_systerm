"""Plan assignments derived from a recorded arrival, never from a travel request."""
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import format_html

from apps.accounts.models import Company
from apps.projects.models import ConstructionObject
from apps.resources.models import Brigade
from apps.resources.position_catalog import planning_brigades, position_key
from .models import CampStay, StaffingSlot
from .plan_assignments import active_on, save_assignment


def objects_for(camp):
    ids = camp.object_links.filter(company_id=camp.company_id).values('construction_object_id')
    return ConstructionObject.objects.filter(company_id=camp.company_id, pk__in=ids).select_related('project')


def matching_role(employee, roles):
    if employee.position_id:
        mapped = roles.filter(position_mapping__position_id=employee.position_id).first()
        if mapped:
            return mapped
    key = position_key(employee.display_position)
    if not key:
        return None
    matches = [role for role in roles if position_key(role.name) == key]
    return matches[0] if len(matches) == 1 else None


def assignments(person):
    return person.assignments.filter(company_id=person.company_id, planning_position__isnull=False,
                                     cancelled_at=None).exclude(replaced_on=F('assigned_from'))


def assign(user, stay, obj, role):
    person = stay.person
    day = stay.arrived_on
    upcoming = assignments(person).filter(assigned_from__gt=day).order_by('assigned_from').first()
    end = upcoming.assigned_from - timedelta(days=1) if upcoming else None
    return save_assignment(user, dict(employee=person.employee, planning_position=role,
                                      construction_object=obj, housing_camp=stay.camp,
                                      assigned_from=day, assigned_until=end), from_arrival=True)


def auto_assign(user, stay):
    person = stay.person
    if not person.employee_id or not person.employee.is_active or not stay.camp.is_active:
        return
    if assignments(person).filter(active_on(stay.arrived_on)).exists():
        return
    objects = list(objects_for(stay.camp)[:2])
    if len(objects) == 1:
        role = matching_role(person.employee, planning_brigades(user.company))
        if role:
            assign(user, stay, objects[0], role)


def prompt(request, stays):
    assigned = StaffingSlot.objects.filter(
        active_on(OuterRef('arrived_on')), company=request.user.company,
        person_id=OuterRef('person_id'), planning_position__isnull=False,
    )
    pending = stays.filter(~Exists(assigned), person__employee__is_active=True).select_related('person__employee')
    for stay in pending:
        url = reverse('personnel:plan_assignment_create') + f'?arrival={stay.pk}'
        messages.warning(request, format_html(
            'Заезд сохранён. {} без привязки. <a href="{}">Выбрать объект и должность</a>',
            stay.person.display_name, url))


class ArrivalChoice(forms.Form):
    construction_object = forms.ModelChoiceField(label='Объект привязки', queryset=ConstructionObject.objects.none())
    planning_position = forms.ModelChoiceField(label='Должность плана', queryset=Brigade.objects.none())

    def __init__(self, data, stay):
        super().__init__(data)
        objects = self.fields['construction_object']
        objects.queryset = objects_for(stay.camp)
        objects.label_from_instance = lambda obj: f'{obj.project.name} · {obj.name}'
        roles = self.fields['planning_position']
        roles.queryset = planning_brigades(stay.company).select_related('group').order_by('name', 'pk')
        roles.label_from_instance = lambda role: f'{role.name} · {role.group or "Без группы"} №{role.pk}'
        if not self.is_bound:
            choices = list(objects.queryset[:2])
            if len(choices) == 1:
                objects.initial = choices[0]
            if not choices:
                objects.help_text = 'Сначала свяжите местонахождение со строительным объектом.'
            roles.initial = matching_role(stay.person.employee, roles.queryset)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select'


@transaction.atomic
def choose(request):
    company = request.user.company
    stays = CampStay.objects.filter(company=company, person__company=company, camp__company=company,
                                   camp__is_active=True, cancelled_at=None, person__employee__company=company,
                                   person__employee__is_active=True, person__dispatcher_removed_at=None)
    if request.method == 'POST':
        Company.objects.filter(pk=company.pk).update(name=F('name'))
        stays = stays.select_for_update()
    pk = request.GET.get('arrival', '')
    stay = get_object_or_404(stays, pk=int(pk) if pk.isdecimal() and len(pk) <= 18 else 0)
    if assignments(stay.person).filter(active_on(stay.arrived_on)).exists():
        messages.info(request, 'На дату заезда уже есть привязка. Она сохранена.')
        return redirect('personnel:housing')
    form = ArrivalChoice(request.POST if request.method == 'POST' else None, stay)
    if form.is_valid():
        try:
            assign(request.user, stay, form.cleaned_data['construction_object'], form.cleaned_data['planning_position'])
        except ValidationError as exc:
            form.add_error(None, ' '.join(exc.messages))
        else:
            messages.success(request, 'Привязка сохранена с даты заезда.')
            return redirect(reverse('personnel:housing') + f'?camp={stay.camp_id}&date={stay.arrived_on}#roster')
    return render(request, 'personnel/arrival_assignment.html', {'form': form, 'stay': stay})
