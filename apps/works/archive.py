"""Explicit, reversible archive for user-managed work catalogue entries."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect

from apps.audit.models import AuditLog
from core.permissions import PLAN_ROLES, require_roles, scope_queryset

from .models import ComplexObject, ProjectWork, ProjectWorkItem
from .navigation import return_path


KINDS = {
    'object': (ComplexObject, 'комплексный объект'),
    'work': (ProjectWork, 'работу'),
    'item': (ProjectWorkItem, 'работу в составе комплекса'),
}


def _descendant_ids(item):
    """Return the selected item and all descendants without recursive SQL."""
    rows = list(ProjectWorkItem.objects.filter(
        company_id=item.company_id,
        project_work_id=item.project_work_id,
    ).values_list('pk', 'parent_id'))
    children = {}
    for pk, parent_id in rows:
        children.setdefault(parent_id, []).append(pk)
    result, stack = set(), [item.pk]
    while stack:
        pk = stack.pop()
        if pk in result:
            raise ValidationError('В составе комплекса обнаружена циклическая связь. Архивация отменена.')
        result.add(pk)
        stack.extend(children.get(pk, ()))
    return result


def _validate_restore(target):
    if isinstance(target, ProjectWork):
        if target.complex_object_id and target.complex_object.is_archived:
            raise ValidationError('Сначала восстановите комплексный объект.')
    elif isinstance(target, ProjectWorkItem):
        work = target.project_work
        if work.is_archived:
            raise ValidationError('Сначала восстановите комплекс работ.')
        if work.complex_object_id and work.complex_object.is_archived:
            raise ValidationError('Сначала восстановите комплексный объект.')
        if target.parent_id and target.parent.is_archived:
            raise ValidationError('Сначала восстановите родительскую работу в составе комплекса.')


@login_required
def catalogue_archive(request, kind, pk):
    require_roles(request.user, PLAN_ROLES)
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])
    if kind not in KINDS:
        raise Http404
    model, label = KINDS[kind]
    restore = request.POST.get('action') == 'restore'
    destination = return_path(request)
    try:
        with transaction.atomic():
            queryset = scope_queryset(model.objects.select_for_update(), request.user)
            if model is ProjectWork:
                queryset = queryset.select_related('complex_object')
            elif model is ProjectWorkItem:
                queryset = queryset.select_related('project_work__complex_object', 'parent')
            target = get_object_or_404(queryset, pk=pk)
            if restore:
                _validate_restore(target)
            before = target.is_archived
            target.is_archived = not restore
            target.save(update_fields=['is_archived', 'updated_at'])
            affected = [target.pk]
            if isinstance(target, ProjectWorkItem):
                affected = sorted(_descendant_ids(target))
                ProjectWorkItem.objects.filter(
                    company=request.user.company, pk__in=affected,
                ).update(is_archived=not restore)
            AuditLog.objects.create(
                user=request.user,
                action='UPDATE',
                entity_type=target._meta.label,
                entity_id=str(target.pk),
                old_value={'is_archived': before},
                new_value={'is_archived': not restore, 'affected_ids': affected},
                comment=('Восстановлен из архива ' if restore else 'Перенесён в архив ') + label,
            )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages))
    else:
        messages.success(request, ('Восстановлено: ' if restore else 'Перенесено в архив: ') + target.name)
    return redirect(destination)
