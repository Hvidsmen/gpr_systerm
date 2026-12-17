"""Quantity-only resource entry for external construction objects."""
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from apps.resources.models import Brigade, EquipmentType
from apps.resources.position_catalog import position_key
from .dispatch import plans, record_section_change
from .models import EmployeeActivity, EquipmentActivity, LaborFact, EquipmentFact, FactSectionDay


class ExtraResource(forms.Form):
    resource = forms.IntegerField(required=False, min_value=1)
    name = forms.CharField(required=False, max_length=150)
    count = forms.IntegerField(required=False, min_value=0, max_value=2147483647)

    def clean(self):
        data = super().clean()
        if not self.errors and self.has_changed():
            if bool(data['resource']) == bool(position_key(data['name'])) or data['count'] is None:
                raise ValidationError('Выберите позицию или введите новое название и укажите количество.')
        return data


ExtraRows = forms.formset_factory(ExtraResource, extra=1, max_num=250, validate_max=True)


def resource_day(request, context, obj, day, section, bound):
    labor = section == 'labor'
    model, fact, detail, key, amount = (
        (Brigade, LaborFact, EmployeeActivity, 'brigade_id', 'actual_workers') if labor else
        (EquipmentType, EquipmentFact, EquipmentActivity, 'equipment_type_id', 'actual_count')
    )
    scope = dict(company=obj.company, construction_object=obj, date=day)
    status, _ = FactSectionDay.objects.get_or_create(**scope, section=section)
    facts = fact.objects.filter(**scope)
    expected = plans(obj, day)[1]['labor' if labor else 'equipment']
    catalogue = model.objects.filter(company=obj.company, is_active=True, merge_source__isnull=True)
    if not labor:
        catalogue = catalogue.filter(parent=None)

    def has_details():
        return detail.objects.filter(**scope).exists() or (
            not labor and (facts.exclude(equipment_number='').exists() or facts.filter(equipment__isnull=False).exists())
        )

    def totals():
        return dict(facts.values_list(key, amount))

    previous = totals()
    rows = []
    counts = forms.Form(request.POST if bound else None)
    for resource in model.objects.filter(company=obj.company, pk__in=set(previous) | set(expected)).order_by('name'):
        field = f'count_{resource.pk}'
        counts.fields[field] = forms.IntegerField(
            initial=previous.get(resource.pk), label=resource.name, required=resource.pk in previous,
            min_value=0, max_value=2147483647, widget=forms.NumberInput(attrs={'class': 'form-control'}),
        )
        rows.append((resource, expected.get(resource.pk, 0), counts[field]))
    extra = ExtraRows(request.POST if bound else None)
    comment = request.POST.get('deviation_comment', status.deviation_comment).strip()[:4000]
    revision = request.POST.get('revision', '') if bound else status.revision
    if has_details():
        context.update(editable=False, error='За этот день уже есть подробные записи. Изменение сводных количеств заблокировано.')
    elif bound and str(status.revision) != revision:
        context.update(editable=False, error='Факт изменился. Откройте день заново.')
    elif bound and counts.is_valid() and extra.is_valid():
        try:
            with transaction.atomic():
                # Keep the object → revision lock order used by dispatcher writes.
                if not type(obj).objects.filter(pk=obj.pk, company=obj.company, is_external=True).update(name=F('name')):
                    raise ValidationError('Режим объекта изменился. Обновите страницу.')
                if (not FactSectionDay.objects.filter(
                        pk=status.pk, revision=status.revision).update(revision=F('revision') + 1)
                        or has_details() or previous != totals()):
                    raise ValidationError('Факт изменился. Обновите страницу.')
                values = {item.pk: counts.cleaned_data[field.name] for item, _, field in rows
                          if counts.cleaned_data[field.name] is not None}
                # Serialize additions across different objects of the same company.
                if any(row.get('name') for row in extra.cleaned_data):
                    type(obj.company).objects.select_for_update().get(pk=obj.company_id)
                available = catalogue.in_bulk() if any(extra.cleaned_data) else {}
                for row in extra.cleaned_data:
                    if not row:
                        continue
                    pk = row['resource']
                    if pk is None:
                        name = ' '.join(row['name'].split())
                        matches = [r for r in available.values() if r.is_external and position_key(r.name) == position_key(name)]
                        if len(matches) > 1:
                            raise ValidationError('Есть несколько внешних позиций с таким названием. Выберите из списка.')
                        if not matches and any(
                            position_key(existing) == position_key(name)
                            for existing in model.objects.filter(company=obj.company, is_external=True, is_active=False)
                            .values_list('name', flat=True)
                        ):
                            raise ValidationError('Такая внешняя позиция неактивна или на проверке. Проверьте справочник.')
                        item = matches[0] if matches else model.objects.create(company=obj.company, name=name, is_external=True)
                        pk = item.pk
                        available[pk] = item
                    if pk not in available or pk in values:
                        raise ValidationError('Позиция уже введена или недоступна. Проверьте список.')
                    values[pk] = row['count']
                confirm = request.POST.get('action') == 'confirm'
                if confirm and expected and not comment and any(
                    values.get(pk, 0) != expected.get(pk, 0) for pk in set(values) | set(expected)
                ):
                    raise ValidationError('Укажите причину отклонения от СМГ.')
                for pk, count in values.items():
                    if previous.get(pk) != count:
                        fact.objects.update_or_create(**scope, **{key: pk}, defaults={amount: count})
                # Fact writes also invalidate confirmations and increment the revision.
                current = FactSectionDay.objects.get(pk=status.pk)
                current.deviation_comment = comment
                current.confirmed_at = timezone.now() if confirm else None
                current.confirmed_by = request.user if confirm else None
                current.save()
                record_section_change(request, obj, day, section, current, [
                    {key: pk, amount: value} for pk, value in previous.items()
                ])
            messages.success(request, 'Факт подтверждён.' if confirm else 'Черновик сохранён.')
            query = urlencode(dict(construction_object=obj.pk, date=day.isoformat(), section=section))
            return redirect(reverse('production:fact_day_workspace') + '?' + query)
        except ValidationError as exc:
            context['error'] = ' '.join(exc.messages)
        except IntegrityError:
            context['error'] = 'Не удалось сохранить данные. Обновите страницу и проверьте позиции.'
    context.update(object=obj, day=day, status=status, revision=revision, rows=rows, extra=extra,
                   comment=comment, catalogue=list(catalogue.order_by('name', 'pk')), labor=labor)
    return render(request, 'production/external_fact.html', context, status=400 if bound else 200)
