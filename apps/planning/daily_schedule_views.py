from decimal import Decimal
import json
from django import forms
from django.forms import formset_factory
from django.core.exceptions import ValidationError, PermissionDenied
from django.contrib import messages
from django.shortcuts import get_object_or_404, render, redirect
from django.http import JsonResponse
from django.urls import reverse
from django.views import View
from core.permissions import require_roles, READ_ROLES, PLAN_ROLES, RMM_SERVICE, role_code,scope_queryset
from .models import GlobalPlanVersion, DailySchedule, DailyScheduleEntry
from . import daily_schedule as service


class MonthForm(forms.Form):
    month=forms.DateField(label='Месяц дневного СМГ',widget=forms.DateInput(attrs={'type':'date'},format='%Y-%m-%d'))


def summary(entry):
    before,after=service.totals(entry,entry.original),service.totals(entry,entry.rows)
    items={str(i['id']):i for i in entry.metadata.get('items',[])}
    result=[]
    for key in sorted(before.keys()|after.keys()):
        field=key.split(':')[-1]
        label=next(label for name,label,_ in service.FIELDS[entry.kind] if name==field)
        if entry.kind=='work':
            item=items.get(key.split(':')[0]);label=(item['name']+' · '+item['unit']) if item else 'Объём · '+entry.metadata.get('unit','')
        a,b=before.get(key,Decimal(0)),after.get(key,Decimal(0))
        if field=='planned_count':
            count=Decimal(service.bounds(entry.schedule.month)[1].day)
            a,b=a/count,b/count
            label='Средняя численность, чел.' if entry.kind=='labor' else 'Среднее количество, ед.'
        result.append(dict(label=label,before=a,after=b,delta=b-a,field=field,item_id=key.split(':')[0] if entry.kind=='work' else None))
    order={str(item['id']):index for index,item in enumerate(entry.metadata.get('items',[]))} if entry.kind=='work' else {field:index for index,(field,_,_) in enumerate(service.FIELDS[entry.kind])}
    result.sort(key=lambda row:order.get(row['item_id'] if entry.kind=='work' else row['field'],len(order)))
    if entry.kind=='work' and entry.metadata.get('kind')=='COMPOSITE':
        from types import SimpleNamespace
        generated=service.finalize_work(entry.metadata,entry.rows,SimpleNamespace(start_date=entry.schedule.month,end_date=service.bounds(entry.schedule.month)[1]),entry.metadata.get('history',[]))
        a=sum((Decimal(str(r['quantity'])) for r in entry.metadata.get('original_daily',[])),Decimal(0))
        b=sum((Decimal(str(r['quantity'])) for r in generated['daily']),Decimal(0))
        result.insert(0,dict(label='Готовые комплексы · '+entry.metadata.get('unit',''),before=a,after=b,delta=b-a,field='work_total',item_id=None))
    return result


class DailyScheduleCreate(View):
    def display(self,request,pk,bound=False):
        require_roles(request.user,PLAN_ROLES)
        source=get_object_or_404(GlobalPlanVersion.objects.defer('snapshot'),pk=pk,company=request.user.company)
        form=MonthForm(request.POST if bound else None,initial={'month':source.planning_month or (source.workspace.continuation_start if source.workspace_id else None) or source.start_date.replace(day=1)})
        if bound and form.is_valid():
            try:return redirect('planning:daily_schedule_detail',pk=service.create(request.user,source,form.cleaned_data['month']).pk)
            except ValidationError as exc:form.add_error(None,exc)
        return render(request,'planning/daily_schedule_create.html',dict(source=source,form=form,schedules=source.daily_schedules.order_by('-month','-revision')))
    def get(self,request,pk):return self.display(request,pk)
    def post(self,request,pk):return self.display(request,pk,True)


class DailyScheduleDetail(View):
    def get(self,request,pk,add_form=None):
        require_roles(request.user,READ_ROLES | {RMM_SERVICE})
        schedule=get_object_or_404(scope_queryset(DailySchedule.objects.select_related('construction_object','source').defer('source__snapshot'),request.user),pk=pk)
        from .preparation import record
        preparation=record(schedule)
        from .preparation import resource_editor_allowed
        resource_manager=resource_editor_allowed(request.user,schedule,preparation)
        from .formation_access import can_edit_any_resource,can_edit_resource,configure_add_form,entry_brigade
        resource_editor=can_edit_any_resource(request.user,schedule)
        from .subobject_smg import parent_reference,comparison as parent_comparison
        is_subobject=parent_reference(schedule)
        entries=list(schedule.entries.select_related('gpr_work__section'))
        for entry in entries:
            entry.schedule=schedule
            entry.incomplete=entry.kind=='work' and len(entry.metadata.get('items',[]))<len(entry.metadata.get('valuation_items',entry.metadata.get('items',[])))
            entry.needs_gpr_mapping=is_subobject and entry.kind=='work' and (not entry.gpr_work_id or entry.gpr_work.section.construction_object_id!=schedule.source.construction_object_id)
            entry.can_edit=(entry.kind=='work' and role_code(request.user) in PLAN_ROLES) or (entry.kind!='work' and can_edit_resource(request.user,schedule,entry.kind,entry_brigade(entry)))
            entry.can_delete=(entry.kind=='work' and role_code(request.user) in PLAN_ROLES) or (entry.kind!='work' and can_edit_resource(request.user,schedule,entry.kind,entry_brigade(entry),'delete'))
            entry.comparison=summary(entry)
        from .daily_schedule_matrix import matrix
        editable=schedule.status=='DRAFT' and (role_code(request.user) in PLAN_ROLES or resource_editor)
        from .daily_schedule_approval import current,SECTIONS,requires_approval
        from .estimate_review import check_valid, schedule_signature_matches
        review=current(schedule)
        decisions=list(review.decisions.all()) if review else []
        review_history=list(schedule.approval_reviews.select_related('submitted_by').prefetch_related('decisions').order_by('-number'))
        section_labels={section:label for section,label,_ in SECTIONS}
        section_labels.update({'CEO':'Генеральный директор','ESTIMATE':'Сметчик','ADMIN':'Администратор'})
        action_labels={'APPROVE':'Согласовано','REJECT':'Возвращён на доработку','CANCEL':'Утверждение отменено'}
        latest_rejection=None
        for history_review in review_history:
            for decision in history_review.decisions.all():
                decision.section_label=section_labels.get(decision.section,decision.section)
                decision.action_label=action_labels.get(decision.action,decision.action)
                if decision.action=='REJECT' and (latest_rejection is None or (decision.created_at,decision.pk)>(latest_rejection.created_at,latest_rejection.pk)):
                    latest_rejection=decision
        approved={d.section for d in decisions if d.action=='APPROVE'}
        decided={d.section for d in decisions if d.action in {'APPROVE','REJECT'}}
        from core.plan_approval import SECTION_ACTIONS,DEPARTMENT_ROLES,ROLE_SECTIONS
        from .daily_schedule_approval import route_sections
        applicable_sections=route_sections(schedule)
        ready=applicable_sections<=approved
        latest=schedule.estimate_reviews.select_related('assigned_to').order_by('-pk').first()
        checked=check_valid(schedule,latest)
        estimate_status = latest.status if latest else None
        stale = estimate_status == 'APPROVED' and not checked
        round_changed = stale and schedule.status == 'SUBMITTED' and (
            not review or not schedule_signature_matches(schedule, review.fingerprint))
        role=role_code(request.user)
        from .approval_route import authorized,is_frozen,preview
        from .preparation import project_approver_allowed
        legacy_project_allowed=not is_frozen(schedule) and project_approver_allowed(request.user,schedule)
        route=preview(schedule,request.user)
        route_by_section={row['code']:row for row in route}
        decisions_by_section={decision.section:decision for decision in decisions if decision.action in {'APPROVE','REJECT'}}
        actions=[{'label':label,'action':SECTION_ACTIONS[section],'done':section in decided,
                  'approved':section in approved,
                  'returned':bool(decisions_by_section.get(section) and decisions_by_section[section].action=='REJECT'),
                  'allowed':schedule.status=='SUBMITTED' and (authorized(request.user,schedule,section,assigned) or section=='PROJECT' and legacy_project_allowed) and section not in decided,
                  'owners':route_by_section.get(section,{}).get('owners',[]),'decision':decisions_by_section.get(section)}
                 for section,label,assigned in SECTIONS
                 if section in applicable_sections and not (section in {'SECURITY','SBO'} and schedule.status in {'APPROVED','APPLIED','ARCHIVED'} and section not in approved)]
        own_section=ROLE_SECTIONS.get(role)
        own_assigned=dict((section,assigned) for section,_,assigned in SECTIONS).get(own_section)
        can_return_stage=bool(own_section and own_section not in decided and (
            authorized(request.user,schedule,own_section,own_assigned) or own_section=='PROJECT' and legacy_project_allowed))
        admin_price_override=schedule.status=='SUBMITTED' and ready and estimate_status=='OPEN' and role=='ADMIN'
        final_allowed = schedule.status=='SUBMITTED' and ready and checked and (
            role=='ADMIN' or authorized(request.user,schedule,'CEO','CEO'))
        from apps.accounts.approval_routes import current_instance,route_block
        unified_instance=current_instance(schedule,'SMG')
        approval={'smg_requires_approval':requires_approval(schedule),'smg_review':review,'smg_decisions':decisions,'smg_review_history':review_history,'smg_latest_rejection':latest_rejection,'smg_actions':actions,'smg_checked':checked,
                  'smg_estimator_owners':[latest.assigned_to] if latest else [],
                  'smg_estimate_status':estimate_status, 'smg_estimate_stale':stale,
                  'smg_estimate_completed_at':latest.approved_at if latest else None,
                  'smg_round_changed':round_changed,
                  'smg_can_repeat_estimate':stale and not round_changed and role in PLAN_ROLES
                      and not schedule.is_archived and schedule.status in {'DRAFT','SUBMITTED'},
                  'smg_final_allowed':final_allowed or admin_price_override,'smg_admin_price_override':admin_price_override,'smg_return_allowed':schedule.status=='SUBMITTED' and (role=='ADMIN' or can_return_stage or ready and authorized(request.user,schedule,'CEO','CEO')),'approval_route':route,'approval_route_ready':not any(row['missing'] for row in route),'approval_route_editable':any(row['editable'] for row in route),'unified_approval_instance':unified_instance,'unified_approval':route_block(schedule,'SMG',request.user)}
        from .daily_schedule_table_forms import AddEntryForm
        from .independent_smg_views import ReferenceForm
        reference_form=ReferenceForm(schedule=schedule,user=request.user) if editable and role_code(request.user) in PLAN_ROLES else None
        add_form=add_form or (AddEntryForm(schedule=schedule,user=request.user) if editable else None)
        if add_form and role_code(request.user) not in PLAN_ROLES:configure_add_form(add_form,request.user,schedule)
        from .object_plans import linked_plans
        from .smg_copy import CopyForm
        copy_form=CopyForm(user=request.user,schedule=schedule) if editable and (role_code(request.user) in PLAN_ROLES or schedule.source_id) else None
        if copy_form and not copy_form.fields['scope'].choices:copy_form=None
        from .smg_ui import editor_context
        from apps.works.models import ProjectWork
        parent_choices=ProjectWork.objects.filter(company=request.user.company,section__construction_object_id=schedule.source.construction_object_id,merged_source__isnull=True) if is_subobject else []
        from .work_selection_views import ScheduleBranchForm
        from django.urls import reverse
        editor=editor_context(request.user,schedule,approval,latest)
        layout=matrix(schedule,entries)
        layout['sections'][1]['label']='Должности'
        parent_data=parent_comparison(schedule) if is_subobject else None
        if parent_data:parent_data['rows']=[row for row in parent_data['rows'] if not (row['kind'] in {'labor','equipment'} and row['unit']=='ч')]
        month_options=[{'month':s.month,'url':reverse('planning:daily_schedule_detail',args=[s.pk])} for s in editor['smg_month_choices']]
        unified={'plan_is_daily':True,'plan_kind_label':'СМГ','plan_sections':layout['sections'],'plan_month':schedule.month,
            'work_hierarchy_order':'work_object' if request.GET.get('work_order')=='work_object' else 'object_work',
            'plan_month_options':month_options,'plan_years':sorted({s['month'].year for s in month_options}),
            'plan_can_add_work':editable and role_code(request.user) in PLAN_ROLES,'plan_can_add_resources':editable and bool(resource_editor),
            'plan_add_form':add_form,'plan_add_url':request.path,
            'branch_form':ScheduleBranchForm(schedule=schedule,user=request.user) if editable and role_code(request.user) in PLAN_ROLES else None,'branch_action':request.path}
        return render(request,'planning/daily_schedule_detail.html',dict(gpr_copy_form=copy_form,linked_object_plans=linked_plans(schedule,request.user),schedule=schedule,entries=entries,reference_form=reference_form,can_edit=role_code(request.user) in PLAN_ROLES,table_editable=editable,add_form=add_form or (AddEntryForm(schedule=schedule,user=request.user) if editable else None),has_deviations=any(service.differences(e,e.rows) for e in entries),is_subobject_smg=is_subobject,has_direct_reference=bool(schedule.source_id) and not is_subobject,parent_work_choices=parent_choices,parent_comparison=parent_data,**approval,**layout,**editor,**unified))

    def post(self,request,pk):
        from .formation_access import FORMATION_RESOURCE_ROLES
        require_roles(request.user,PLAN_ROLES | FORMATION_RESOURCE_ROLES)
        schedule=get_object_or_404(DailySchedule,pk=pk,company=request.user.company)
        if request.POST.get('action')=='repeat_estimate':
            from .estimate_review import repeat_schedule_review
            try:
                repeat_schedule_review(request.user, pk, request.POST.get('review_id'))
                messages.success(request, 'СМГ передан сметчику на повторную проверку цен.')
            except ValidationError as exc:
                messages.error(request, ' '.join(exc.messages))
            return redirect('planning:daily_schedule_detail', pk=pk)
        if schedule.status!='DRAFT':raise PermissionDenied('СМГ зафиксирован. Создайте новую редакцию.')
        from .daily_schedule_table import save_table,add_entry
        if request.POST.get('action')=='remove_entry':
            from .plan_workbench import remove_smg_entry
            try:
                remove_smg_entry(request.user,schedule,int(request.POST.get('entry_id','')),int(request.POST.get('revision','')),removal_actions=request.POST.get('crew_removal_actions'))
                messages.success(request,'Строка удалена из СМГ. Справочник сохранён.')
            except (ValueError,TypeError,DailyScheduleEntry.DoesNotExist):messages.error(request,'Строка недоступна. Обновите страницу.')
            except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
            return redirect('planning:daily_schedule_detail',pk=pk)
        if request.content_type=='application/json':
            try:
                payload=json.loads(request.body)
                if not isinstance(payload,dict):raise ValidationError('Неверный запрос.')
                result=save_table(request.user,schedule,payload.get('entries'))
                return JsonResponse({'saved':result['count'],'revisions':result['revisions'],'warnings':result['warnings']})
            except (ValidationError,ValueError) as exc:
                return JsonResponse({'error':'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Неверный формат запроса.'},status=400)
        from .daily_schedule_table_forms import AddEntryForm
        form=AddEntryForm(request.POST,schedule=schedule,user=request.user)
        if role_code(request.user) not in PLAN_ROLES:
            from .formation_access import configure_add_form
            configure_add_form(form,request.user,schedule)
        if form.is_valid():
            try:
                added=add_entry(request.user,schedule,form.cleaned_data)
                entry=added[0] if isinstance(added,list) else added
                entries=added if isinstance(added,list) else [added]
                if all(getattr(row,'_already_present',False) for row in entries):
                    messages.success(request,'Позиция уже есть в СМГ. Перешли к существующей строке; её значения сохранены.')
                elif any(getattr(row,'_already_present',False) for row in entries):
                    messages.success(request,'Новые позиции добавлены, уже имевшиеся строки сохранены. Перешли к первой выбранной строке.')
                else:
                    messages.success(request,'Строка добавлена. Заполните дневные значения в таблице и сохраните изменения.')
                return redirect(reverse('planning:daily_schedule_detail',args=[pk])+'?focus_entry='+str(entry.pk))
            except ValidationError as exc:form.add_error(None,exc)
        return self.get(request,pk,add_form=form)


class DailyScheduleEdit(View):
    def display(self,request,pk,bound=False):
        require_roles(request.user,READ_ROLES | {RMM_SERVICE})
        if bound:
            from .formation_access import FORMATION_RESOURCE_ROLES
            require_roles(request.user,PLAN_ROLES | FORMATION_RESOURCE_ROLES)
        entry=get_object_or_404(DailyScheduleEntry.objects.select_related('schedule__source__construction_object').defer('schedule__source__snapshot'),pk=pk,schedule__in=scope_queryset(DailySchedule.objects.all(),request.user))
        if entry.kind=='work':
            allowed=role_code(request.user) in PLAN_ROLES
        else:
            from .formation_access import can_edit_resource,entry_brigade
            allowed=can_edit_resource(request.user,entry.schedule,entry.kind,entry_brigade(entry))
        editable=entry.schedule.status=='DRAFT' and allowed and not entry.metadata.get('resource_assignment_id')
        if editable and entry.kind!='work':
            from .formation_access import require_entry
            try:require_entry(request.user,entry)
            except (PermissionDenied,ValidationError):editable=False
        if bound and not editable:raise PermissionDenied('Примененный СМГ зафиксирован. Создайте новую редакцию.')
        fields=[field for field in service.FIELDS[entry.kind] if entry.kind not in {'labor','equipment'} or field[0]=='planned_count']
        class DayForm(forms.Form):
            pass
        for key,label,digits in fields:DayForm.base_fields[key]=forms.DecimalField(label=label,min_value=0,max_digits=18,decimal_places=digits,widget=forms.NumberInput(attrs={'class':'form-control form-control-sm','step':str(Decimal(1).scaleb(-digits))}))
        identities=service.identities(entry)
        stored={(r['date'],r.get('item_id')):r for r in entry.rows};original={(r['date'],r.get('item_id')):r for r in entry.original}
        initial=[{key:service.row_value(entry.kind,stored.get((day.isoformat(),item['id']),{}),key) for key,_,_ in fields} for day,item in identities]
        FormSet=formset_factory(DayForm,extra=0,max_num=len(identities),validate_max=True,absolute_max=max(len(identities),1))
        formset=FormSet(request.POST if bound else None,initial=initial)
        if not editable:
            for form in formset:
                for field in form.fields.values():field.disabled=True
        if entry.schedule.locked_before:
            for (day,item),form in zip(identities,formset):
                if day<entry.schedule.locked_before:
                    for field in form.fields.values():field.disabled=True
        error=None
        if bound and formset.is_valid():
            try:
                # Hidden hours are preserved when a user edits the count.
                values=[{**{key:service.row_value(entry.kind,stored.get((day.isoformat(),item['id']),{}),key) for key,_,_ in service.FIELDS[entry.kind]},**form.cleaned_data} for (day,item),form in zip(identities,formset)]
                entry=service.save_entry(request.user,entry,values,int(request.POST.get('revision','-1')))
                if entry.schedule.source_id and service.differences(entry,entry.rows):messages.warning(request,'Месячный итог СМГ отличается от ГПР. Отклонение сохранено и показано в сравнении.')
                else:messages.success(request,'Дневной СМГ сохранен.')
                return redirect('planning:daily_schedule_edit',pk=entry.pk)
            except (ValidationError,ValueError) as exc:error='; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Обновите страницу.'
        display=[]
        for (day,item),form in zip(identities,formset):
            cells=[]
            for key,label,_ in fields:
                base=Decimal(str(service.row_value(entry.kind,original.get((day.isoformat(),item['id']),{}),key)))
                try:value=Decimal(str(form[key].value() or 0).replace(',','.'));delta=value-base
                except Exception:delta=None
                cells.append(dict(field=form[key],base=base,delta=delta,key=key))
            display.append(dict(day=day,item=item,cells=cells))
        visible_summary=[row for row in summary(entry) if entry.kind not in {'labor','equipment'} or row['field']=='planned_count']
        return render(request,'planning/daily_schedule_edit.html',dict(entry=entry,schedule=entry.schedule,formset=formset,rows=display,error=error,editable=editable,comparison=visible_summary,fields=fields))
    def get(self,request,pk):return self.display(request,pk)
    def post(self,request,pk):return self.display(request,pk,True)


class DailyScheduleApply(View):
    def post(self,request,pk):
        require_roles(request.user,READ_ROLES)
        schedule=get_object_or_404(DailySchedule,pk=pk,company=request.user.company)
        try:
            action=request.POST.get('action','apply')
            if action=='apply':
                service.activate(request.user,schedule)
                messages.success(request,'Дневной СМГ применен к оперативным отчетам. Утвержденный ГПР сохранен.')
            elif action=='return_applied':
                from .smg_rework import return_applied
                return_applied(request.user,schedule,request.POST.get('comment',''),request.POST.get('version',''))
                messages.success(request,'СМГ возвращён в доработку. Факт и закрытые дни сохранены. После исправлений повторно проверьте и согласуйте СМГ, затем примените его.')
            else:
                from .daily_schedule_approval import transition
                transition(request.user,schedule,action,request.POST.get('comment',''))
                messages.success(request,'Решение по согласованию СМГ сохранено.')
        except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
        return redirect('planning:daily_schedule_detail',pk=schedule.pk)
