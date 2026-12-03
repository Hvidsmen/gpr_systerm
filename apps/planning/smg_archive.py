"""Archive SMG list rows without breaking operative-plan status and reports."""
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404,redirect
from django.utils import timezone
from django.views import View

from core.permissions import PLAN_ROLES,require_planning_object,require_roles,scope_queryset
from .models import DailySchedule


@transaction.atomic
def set_archived(user,pk,archived):
    require_roles(user,PLAN_ROLES)
    schedule=get_object_or_404(scope_queryset(DailySchedule.objects.all(),user),pk=pk)
    require_planning_object(user,schedule.construction_object_id)
    schedule=DailySchedule.objects.select_for_update().get(pk=schedule.pk,company=user.company)
    if schedule.is_archived==archived:return schedule
    if archived and schedule.status in {'SUBMITTED','APPROVED'}:
        raise ValidationError('СМГ находится на согласовании или уже утверждён. Сначала завершите либо отмените согласование.')
    old={'is_archived':schedule.is_archived,'status':schedule.status}
    if archived:
        schedule.is_archived=True;schedule.archived_at=timezone.now();schedule.archived_by=user
        if schedule.status=='DRAFT':
            schedule.archive_original_status='DRAFT';schedule.status='ARCHIVED'
    else:
        schedule.is_archived=False;schedule.archived_at=None;schedule.archived_by=None
        if schedule.archive_original_status=='DRAFT' and schedule.status=='ARCHIVED':schedule.status='DRAFT'
        schedule.archive_original_status=''
    schedule.save(update_fields=['is_archived','archived_at','archived_by','archive_original_status','status','updated_at'])
    from .daily_schedule_approval import sync
    sync(schedule)
    from apps.audit.models import AuditLog
    AuditLog.objects.create(user=user,action='UPDATE',entity_type='planning.dailyschedule',entity_id=str(schedule.pk),
        old_value=old,new_value={'is_archived':schedule.is_archived,'status':schedule.status},
        comment='СМГ помещён в архив списка' if archived else 'СМГ восстановлен из архива списка')
    return schedule


class SMGArchive(View):
    def post(self,request,pk):
        action=request.POST.get('action')
        if action not in {'archive','restore'}:
            messages.error(request,'Выберите архивирование или восстановление СМГ.')
            return redirect('planning:daily_schedule_list')
        try:
            schedule=set_archived(request.user,pk,action=='archive')
            messages.success(request,'СМГ помещён в архив. Рабочий статус и отчёты сохранены.' if schedule.is_archived
                else 'СМГ восстановлен из архива.')
        except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
        return redirect('planning:daily_schedule_list')
