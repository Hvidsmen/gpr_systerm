"""Assign one catalogue group to selected planning equipment roots."""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.http import Http404, QueryDict
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.permissions import EQUIPMENT_CATALOG_EDIT_ROLES, require_roles
from .models import Equipment, EquipmentCategory, EquipmentType


class EquipmentGroupAssignmentForm(forms.Form):
    category = forms.ChoiceField(label='Новая группа техники')

    def __init__(self, *args, company, **kwargs):
        super().__init__(*args, **kwargs)
        from .group_order import ordered
        groups = ordered(EquipmentCategory.objects.filter(company=company), kind='equipment')
        self.fields['category'].choices = [('', 'Выберите группу'), ('clear', 'Без группы')] + [
            (str(row.pk), row.name) for row in groups
        ]


def list_url(query):
    params = QueryDict(query)
    safe = QueryDict(mutable=True)
    for key in ('name', 'parent', 'category', 'is_active', 'view', 'page'):
        if params.get(key):
            safe[key] = params[key]
    return reverse('resources:equipment_type_list') + ('?' + safe.urlencode() if safe else '')


@login_required
@require_POST
def assign_group(request):
    require_roles(request.user, EQUIPMENT_CATALOG_EDIT_ROLES)
    try:
        ids = {int(value) for value in request.POST.getlist('selected')}
    except (TypeError, ValueError):
        raise Http404('Неверный выбор техники.')
    if any(value < 1 or value > 9223372036854775807 for value in ids):
        raise Http404('Неверный выбор техники.')
    if not 1 <= len(ids) <= 500:
        messages.error(request, 'Выберите от одной до 500 записей техники.')
        return redirect(list_url(request.POST.get('return_query', '')))

    with transaction.atomic():
        form = EquipmentGroupAssignmentForm(request.POST, company=request.user.company, prefix='assignment')
        valid = form.is_valid()
        target_id = None
        if valid:
            value = form.cleaned_data['category']
            if value != 'clear':
                target = EquipmentCategory.objects.select_for_update().filter(
                    company=request.user.company, pk=value).first()
                if not target:
                    form.add_error('category', 'Группа уже удалена. Выберите другую.')
                    valid = False
                else:
                    target_id = target.pk

        selected = list(EquipmentType.objects.select_for_update().filter(
            company=request.user.company, pk__in=ids, merge_source__isnull=True).order_by('pk'))
        if len(selected) != len(ids):
            raise Http404('Одна из выбранных записей техники недоступна. Обновите список.')
        root_ids = {row.parent_id or row.pk for row in selected}
        roots = list(EquipmentType.objects.select_for_update().filter(
            company=request.user.company, pk__in=root_ids, parent__isnull=True,
            merge_source__isnull=True).order_by('pk'))
        if len(roots) != len(root_ids):
            raise Http404('Одна из плановых позиций техники недоступна. Обновите список.')

        if valid:
            changed = [row for row in roots if row.category_id != target_id]
            changed_ids = [row.pk for row in changed]
            model_count = machine_count = 0
            if changed_ids:
                from apps.audit.models import AuditLog
                now = timezone.now()
                EquipmentType.objects.filter(company=request.user.company, pk__in=changed_ids).update(
                    category_id=target_id, updated_at=now)
                model_count = EquipmentType.objects.filter(
                    company=request.user.company, parent_id__in=changed_ids).update(
                        category_id=target_id, updated_at=now)
                machine_count = Equipment.objects.filter(company=request.user.company, merged_into__isnull=True).filter(
                    Q(type_id__in=changed_ids) | Q(type__parent_id__in=changed_ids)).update(
                        catalogue_group_id=target_id, updated_at=now)
                AuditLog.objects.bulk_create([
                    AuditLog(user=request.user, action='UPDATE', entity_type='resources.EquipmentType',
                        entity_id=str(row.pk), old_value={'category_id': row.category_id},
                        new_value={'category_id': target_id},
                        comment='Массовая смена группы техники для планирования')
                    for row in changed
                ])
            messages.success(request,
                f'Группа техники сохранена. Изменено плановых позиций: {len(changed)} из {len(roots)}. '
                f'Обновлено моделей: {model_count}, машин с номерами: {machine_count}.')
            return redirect(list_url(request.POST.get('return_query', '')))

    return render(request, 'resources/equipment_bulk_group.html', {
        'form': form, 'rows': selected, 'root_count': len(roots),
        'return_query': request.POST.get('return_query', ''),
        'return_url': list_url(request.POST.get('return_query', '')),
    }, status=400)
