"""Assign catalogue groups to selected positions without changing other fields."""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST, require_http_methods
from core.permissions import PERSONNEL_CATALOG_EDIT_ROLES, require_roles
from .models import Brigade, BrigadeGroup, BrigadeMacroGroup, BrigadeGroupAssignmentBatch


class GroupAssignmentForm(forms.Form):
    group = forms.ChoiceField(label='Группа', required=False)

    def __init__(self, *args, company, **kwargs):
        super().__init__(*args, **kwargs)
        for name, model in [('group', BrigadeGroup)]:
            self.fields[name].choices = [('', 'Не менять'), ('clear', 'Без группы' if name == 'group' else 'Без макрогруппы')] + [
                (str(row.pk), row.name) for row in model.objects.filter(company=company).order_by('name', 'pk')]

    def clean(self):
        data = super().clean()
        if not self.errors and not any(data.values()):
            raise forms.ValidationError('Выберите группу для изменения.')
        return data


def list_url(query):
    params = QueryDict(query)
    safe = QueryDict(mutable=True)
    for key in ('name','group','staffing_current','active_employees','view','page'):
        if params.get(key):
            safe[key] = params[key]
    return reverse('resources:brigade_list') + ('?' + safe.urlencode() if safe else '')


@login_required
@require_POST
def assign_groups(request):
    require_roles(request.user, PERSONNEL_CATALOG_EDIT_ROLES)
    try:
        ids = {int(value) for value in request.POST.getlist('selected')}
    except (TypeError, ValueError):
        raise Http404('Неверный выбор должностей.')
    if any(value < 1 or value > 9223372036854775807 for value in ids):
        raise Http404('Неверный выбор должностей.')
    if not 1 <= len(ids) <= 500:
        messages.error(request, 'Выберите от одной до 500 должностей.')
        return redirect(list_url(request.POST.get('return_query', '')))
    with transaction.atomic():
        form = GroupAssignmentForm(request.POST, company=request.user.company, prefix='assignment')
        valid = form.is_valid()
        # Lock group targets before positions, following the group merge lock order.
        if valid:
            for name, model in [('group', BrigadeGroup)]:
                value = form.cleaned_data[name]
                if value and value != 'clear' and not model.objects.select_for_update().filter(company=request.user.company, pk=value).exists():
                    form.add_error(name, 'Группа уже удалена. Выберите другую.')
                    valid = False
        rows = list(Brigade.objects.select_for_update().filter(
            company=request.user.company, pk__in=ids, merge_source__isnull=True).order_by('pk'))
        if len(rows) != len(ids):
            raise Http404('Одна из выбранных должностей недоступна. Обновите список.')
        if valid:
            updates = {name + '_id': None if value == 'clear' else int(value)
                       for name, value in form.cleaned_data.items() if value}
            changed = [row for row in rows if any(getattr(row, key) != value for key, value in updates.items())]
            if changed:
                from apps.audit.models import AuditLog
                batch=BrigadeGroupAssignmentBatch.objects.create(company=request.user.company,created_by=request.user,
                    rows=[{'brigade_id':row.pk,'name':row.name,'before_group_id':row.group_id,
                           'after_group_id':updates.get('group_id',row.group_id)} for row in changed])
                AuditLog.objects.bulk_create([AuditLog(user=request.user, action='UPDATE', entity_type='resources.Brigade',
                    entity_id=str(row.pk), old_value={key: getattr(row, key) for key in updates}, new_value=updates,
                    comment=f'Массовое назначение группы должностей · операция №{batch.pk}') for row in changed])
                Brigade.objects.filter(company=request.user.company, pk__in=[row.pk for row in changed]).update(**updates, updated_at=timezone.now())
            messages.success(request, f'Группы сохранены. Изменено должностей: {len(changed)} из {len(rows)}.')
            return redirect(list_url(request.POST.get('return_query', '')))
    return render(request, 'resources/brigade_bulk_group.html', {
        'form': form, 'rows': rows, 'return_query': request.POST.get('return_query', ''),
        'return_url': list_url(request.POST.get('return_query', '')),
    }, status=400)


def assignment_check(batch,*,lock=False):
    ids={row['brigade_id'] for row in batch.rows}
    query=Brigade.objects.filter(company=batch.company,pk__in=ids).select_related('group')
    if lock:query=query.select_for_update()
    positions={row.pk:row for row in query}
    group_query=BrigadeGroup.objects.filter(company=batch.company,
        pk__in={item.get('before_group_id') for item in batch.rows if item.get('before_group_id')})
    if lock:group_query=group_query.select_for_update()
    groups={row.pk:row for row in group_query}
    conflicts=[];entries=[]
    if batch.reverted_at:conflicts.append('Эта операция уже отменена.')
    for saved in batch.rows:
        position=positions.get(saved['brigade_id'])
        if not position:
            conflicts.append(f'Должность «{saved.get("name") or saved["brigade_id"]}» удалена или недоступна.')
            continue
        if hasattr(position,'merge_source'):
            conflicts.append(f'Должность «{position.name}» после операции была объединена с другой.')
        if position.group_id!=saved.get('after_group_id'):
            conflicts.append(f'У должности «{position.name}» группа уже изменена повторно.')
        before_id=saved.get('before_group_id')
        if before_id and before_id not in groups:
            conflicts.append(f'Предыдущая группа для должности «{position.name}» была удалена.')
        entries.append({'position':position,'before':groups.get(before_id),'after':position.group,
            'before_id':before_id,'after_id':saved.get('after_group_id')})
    return {'available':not conflicts,'conflicts':list(dict.fromkeys(conflicts)),'entries':entries}


@login_required
def assignment_history(request):
    require_roles(request.user,PERSONNEL_CATALOG_EDIT_ROLES)
    batches=list(BrigadeGroupAssignmentBatch.objects.filter(company=request.user.company)
        .select_related('created_by','reverted_by')[:100])
    groups={row.pk:row.name for row in BrigadeGroup.objects.filter(company=request.user.company)}
    for batch in batches:
        target_ids={row.get('after_group_id') for row in batch.rows}
        target_id=next(iter(target_ids)) if len(target_ids)==1 else None
        batch.target_label=('Без группы' if target_ids=={None} else groups.get(target_id,'Удалённая группа')
            if len(target_ids)==1 else 'Несколько групп')
    return render(request,'resources/brigade_group_history.html',{'batches':batches})


@login_required
@require_http_methods(['GET','POST'])
def undo_assignment(request,pk):
    require_roles(request.user,PERSONNEL_CATALOG_EDIT_ROLES)
    batch=get_object_or_404(BrigadeGroupAssignmentBatch,company=request.user.company,pk=pk)
    error=''
    if request.method=='POST':
        reason=request.POST.get('reason','').strip()
        if request.POST.get('confirm')!='on':error='Подтвердите отмену операции галочкой.'
        elif not reason:error='Укажите причину отмены.'
        else:
            with transaction.atomic():
                batch=BrigadeGroupAssignmentBatch.objects.select_for_update().get(company=request.user.company,pk=pk)
                result=assignment_check(batch,lock=True)
                if result['available']:
                    from apps.audit.models import AuditLog
                    now=timezone.now();logs=[]
                    for entry in result['entries']:
                        position=entry['position'];before=entry['before_id'];after=entry['after_id']
                        Brigade.objects.filter(company=request.user.company,pk=position.pk).update(group_id=before,updated_at=now)
                        logs.append(AuditLog(user=request.user,action='UPDATE',entity_type='resources.Brigade',
                            entity_id=str(position.pk),old_value={'group_id':after},new_value={'group_id':before},
                            comment=f'Отмена назначения группы · операция №{batch.pk}: {reason}'))
                    AuditLog.objects.bulk_create(logs)
                    batch.reverted_at=now;batch.reverted_by=request.user;batch.revert_reason=reason
                    batch.save(update_fields=['reverted_at','reverted_by','revert_reason','updated_at'])
                    messages.success(request,f'Назначение группы отменено. Восстановлено должностей: {len(result["entries"])}.')
                    return redirect('resources:brigade_list')
                error='Отмена заблокирована: '+ ' '.join(result['conflicts'])
    result=assignment_check(batch)
    return render(request,'resources/brigade_group_undo.html',{'batch':batch,'result':result,'error':error})
