from datetime import date
from uuid import uuid4
from urllib.parse import urlencode
from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError,PermissionDenied
from django.shortcuts import render,redirect,get_object_or_404
from django.urls import reverse
from django.views import View
from django.db import transaction
from django.utils import timezone
from core.permissions import role_code,role_codes,ROLES,ASSIGNABLE_ROLES,require_roles,scope_queryset,DISPATCHER_ROLES,ESTIMATOR,ESTIMATOR_HEAD,ESTIMATOR_ROLES
from apps.accounts.models import User
from apps.projects.models import ConstructionObject
from .models import WorkTask,EstimateReviewTask
from . import task_services as service


class CreateForm(forms.Form):
    title=forms.CharField(label='Задание',max_length=255)
    description=forms.CharField(label='Что нужно сделать',widget=forms.Textarea,max_length=8000)
    assigned_to=forms.ModelChoiceField(label='Исполнитель',queryset=User.objects.none())
    due_date=forms.DateField(label='Срок',required=False,widget=forms.DateInput(attrs={'type':'date'}))
    construction_object=forms.ModelChoiceField(label='Объект / субобъект',queryset=ConstructionObject.objects.none(),required=False)
    def __init__(self,*args,user,remark=False,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields['assigned_to'].queryset=User.objects.filter(company=user.company,is_active=True,role__code__in=({'ADMIN','PLANNER'} if remark else ROLES-{'OBSERVER'}))
        self.fields['construction_object'].queryset=scope_queryset(ConstructionObject.objects.all(),user)
        if remark:self.fields.pop('construction_object')


def gpr_link(task):
    from .models import GlobalPlanVersion
    workspace_id=GlobalPlanVersion.objects.filter(
        pk=task.version_id,company_id=task.company_id,
    ).values_list('workspace_id',flat=True).first()
    return reverse('planning:workspace_edit' if workspace_id else 'planning:global_detail',args=[task.version_id])


def link(task):
    if task.kind=='PASS':return reverse('personnel:pass_task',args=[task.pk])
    if task.key.startswith(('personnel-movement-batch:','personnel-movement-approval:')):return None
    if task.key.startswith('personnel-recruitment-approval:'):
        from apps.personnel.recruitment_request_workflow import task_request_id
        request_id=task_request_id(task)
        return reverse('personnel:recruitment_detail',args=[request_id]) if request_id else None
    if task.key.startswith('zup-schedule-change:'):
        from apps.personnel.models import ScheduleChangeRequest
        row=ScheduleChangeRequest.objects.filter(company=task.company,task_key=task.key).first()
        if row:return reverse('personnel:person_schedule',args=[row.person_id])
    if task.kind=='TRAINING' and task.key.startswith('training:'):
        return reverse('accounts:training_enter',args=[task.key.split(':')[1]])
    if task.key.startswith('actuation-reason:'):return reverse('production:actuation_reason_review',args=[int(task.key.rsplit(':',1)[1])])
    if task.catalogue_request_id:return reverse('resources:catalogue_review_detail',args=[task.catalogue_request_id])
    if task.key.startswith(('prepare-resources:','profile-resources:')):
        if task.schedule_id:return reverse('planning:daily_schedule_detail',args=[task.schedule_id])+'#smg-matrix'
        return gpr_link(task)+'#work-resources' if task.version_id else None
    if task.key.startswith('smg-update:'):
        return reverse('planning:daily_schedule_detail',args=[task.schedule_id]) if task.schedule_id else gpr_link(task)
    if task.kind=='FACT':return reverse('production:fact_day_workspace')+'?'+urlencode({'construction_object':task.construction_object_id,'date':task.fact_date.isoformat()})
    if task.kind=='SUBMISSION' and task.schedule_id:return reverse('planning:daily_schedule_detail',args=[task.schedule_id])
    if task.estimate_id:return reverse('planning:estimate_review_detail',args=[task.estimate_id])
    if task.carryover_id:return reverse('planning:carryover_task_detail',args=[task.carryover_id])
    if task.schedule_id:return reverse('planning:daily_schedule_detail',args=[task.schedule_id])
    if task.version_id:return gpr_link(task)
    return None


class TaskList(View):
    def get(self,request):
        require_roles(request.user,ASSIGNABLE_ROLES)
        from core.permissions import CATALOG_MANAGER_ROLES
        catalogue_role=role_code(request.user) in CATALOG_MANAGER_ROLES
        if not catalogue_role:service.generate_daily(request.user)
        if role_code(request.user)=='ADMIN':
            for dispatcher in User.objects.filter(company=request.user.company,is_active=True,role__code__in=DISPATCHER_ROLES).select_related('role','company'):service.generate_daily(dispatcher)
        if catalogue_role:
            from apps.resources.catalogue_tasks import sync_company
            complete = sync_company(request.user.company, for_inbox=True)
        else:
            complete = service.sync_company(request.user.company, for_inbox=True)
        if role_code(request.user) in {'ADMIN','PRODUCTION_HEAD'}:
            from apps.production.actuation_reasons import sync_company as sync_reasons
            if not sync_reasons(request.user.company, for_inbox=True):
                complete = False
        if not complete:
            messages.warning(request, 'Часть заданий не удалось обновить. Показаны сохранённые задания. '
                             'Если сообщение повторяется, обратитесь к администратору.')
        tasks=service.visible(request.user)
        company_viewer=role_code(request.user) in {'ADMIN','CEO'}
        mode=request.GET.get('status','active' if company_viewer else 'not_taken')
        valid_statuses={'not_taken','in_progress','history','active','overdue','all'} | set(dict(WorkTask._meta.get_field('status').choices))
        if mode not in valid_statuses:mode='not_taken'
        scope=request.GET.get('scope','all' if company_viewer else 'incoming')
        if scope not in {'incoming','outgoing','all'} or scope=='all' and role_code(request.user) not in {'ADMIN','OBSERVER','CEO'}:scope='incoming'
        tasks=service.filter_scope(tasks,request.user,scope)
        from apps.accounts.models import Role
        roles=Role.objects.filter(code__in=ROLES).order_by('name') if company_viewer else Role.objects.none()
        selected_role=request.GET.get('role','') if company_viewer else ''
        if selected_role and not roles.filter(code=selected_role).exists():selected_role=''
        tasks=service.filter_role(tasks,selected_role)
        kind=request.GET.get('kind','')
        if kind in dict(WorkTask._meta.get_field('kind').choices):tasks=tasks.filter(kind=kind)
        else:kind=''
        stages=[{'value':value,'label':label,'count':service.filter_status(tasks,value).count()} for value,label in [('not_taken','Ещё не взяты'),('in_progress','В работе'),('history','История')]]
        tasks=service.filter_status(tasks,mode)
        from django.core.paginator import Paginator
        page=Paginator(tasks.select_related('assigned_to__role','created_by','construction_object').order_by('due_date','-created_at','-pk'),50).get_page(request.GET.get('page'))
        return render(request,'planning/task_list.html',{'roles':roles,'selected_role':selected_role,'page':page,'stages':stages,'kind':kind,'can_view_all':role_code(request.user) in {'ADMIN','OBSERVER','CEO'},'status_options':[('active','Все активные'),('overdue','Просроченные'),('IN_REVIEW','На проверке автора'),('all','Все статусы'),('DONE','Выполненные'),('CLOSED_ADMIN','Принудительно закрытые'),('SUPERSEDED','Заменённые / отменённые')],'status':mode,'scope':scope,'kinds':[choice for choice in WorkTask._meta.get_field('kind').choices if not catalogue_role or choice[0] in {'CATALOGUE','TRAINING','MANUAL'}],'can_create':role_code(request.user) in ROLES-{'OBSERVER','FUEL_WAREHOUSE','CEO'} and not catalogue_role,'needs_objects':role_code(request.user) in {'DISPATCHER','PERSONNEL_DISPATCHER','MECHANIZATION_DISPATCHER'} and not request.user.assigned_objects.exists()})


class TaskTemplateList(View):
    def get(self, request):
        require_roles(request.user, ASSIGNABLE_ROLES)
        from .task_templates import catalogue
        return render(request, 'planning/task_template_list.html', catalogue(request.user.company))


class TaskCreate(View):
    def display(self,request,bound=False):
        require_roles(request.user,ROLES-{'OBSERVER'})
        estimate=None;work_id=None
        if request.GET.get('estimate'):
            require_roles(request.user,{'ADMIN'} | ESTIMATOR_ROLES)
            query=EstimateReviewTask.objects.select_related('version','schedule').defer('version__snapshot').filter(company=request.user.company,status='OPEN')
            codes=role_codes(request.user)
            if codes.isdisjoint({'ADMIN',ESTIMATOR_HEAD}):query=query.filter(assigned_to=request.user)
            estimate=get_object_or_404(query,pk=request.GET['estimate'])
            from .estimate_review import work_ids,target
            if request.GET.get('work'):
                try:work_id=int(request.GET['work'])
                except ValueError:raise ValidationError('Неверная работа.')
                if work_id not in work_ids(target(estimate)):raise PermissionDenied
        initial={'assigned_to':estimate.created_by_id,'title':'Исправить работу' if work_id else 'Уточнить план'} if estimate else {}
        form=CreateForm(request.POST if bound else None,user=request.user,remark=bool(estimate),initial=initial)
        if bound and form.is_valid():
            d=form.cleaned_data
            try:
                if estimate:task=service.create_remark(request.user,estimate,d['assigned_to'],d['title'],d['description'],work_id=work_id,due=d['due_date'])
                else:
                    task=service.ensure(request.user.company,f'manual:{uuid4()}',kind='MANUAL',title=d['title'],description=d['description'],assigned_to=d['assigned_to'],created_by=request.user,due_date=d['due_date'],construction_object=d.get('construction_object'))
                return redirect('planning:task_detail',pk=task.pk)
            except ValidationError as e:form.add_error(None,e)
        return render(request,'planning/task_create.html',{'form':form,'estimate':estimate})
    def get(self,request):return self.display(request)
    def post(self,request):return self.display(request,True)


class TaskDetail(View):
    def get(self,request,pk):
        task=get_object_or_404(service.visible(request.user).select_related('assigned_to','created_by','construction_object','work'),pk=pk)
        if task.kind=='PASS':return redirect(link(task))
        if task.key.startswith(('personnel-movement-batch:','personnel-movement-approval:')):
            # Backfill notices for movement tasks created before initial mail
            # synchronisation was added.  queue_task is idempotent, so opening
            # an already synchronised task never sends a duplicate message.
            from apps.personnel.departure_workflow import sync_approval_task,task_route_rows
            row=task_route_rows(task).filter(status__in=['PENDING_APPROVAL','RETURNED']).first()
            if row:
                sync_approval_task(row)
                task.refresh_from_db()
        return self.show(request,task)
    def show(self,request,task):
        from .daily_schedule_approval import next_action
        from apps.production.dispatch import LABELS,required_fact_sections
        required=required_fact_sections(task.assigned_to)
        next_label=('Открыть актуализацию СМГ' if task.schedule_id else 'Создать актуализацию СМГ') if task.key.startswith('smg-update:') else next_action(task.schedule) if task.kind=='SUBMISSION' and task.schedule_id else ''
        movement_batch=task.key.startswith(('personnel-movement-batch:','personnel-movement-approval:'))
        movement_rows=[]
        if movement_batch:
            from apps.personnel.models import MovementReviewRequest
            from apps.personnel.departure_workflow import active_route_roles,movement_scope,parallel_progress,route_summary,travel_details_complete
            from django.template.loader import render_to_string
            movement_rows=MovementReviewRequest.objects.filter(company=request.user.company)
            if task.key.startswith('personnel-movement-batch:'):movement_rows=movement_rows.filter(approval_batch=task.key.split(':',1)[1])
            else:movement_rows=movement_rows.filter(pk=task.key.rsplit(':',1)[1])
            movement_rows=movement_rows.select_related('person','from_camp','to_camp').order_by('person__full_name','pk')
            for row in movement_rows:
                row.route_steps=route_summary(row)
                row.route_parallel_approved,row.route_parallel_total=parallel_progress(row.route_steps)
                row.travel_details_complete=travel_details_complete(row)
                row.show_travel_details=row.route_steps[2]['status']!='WAITING'
                row.needs_travel_details='PEREVAKHTA_SPECIALIST' in active_route_roles(row) and not row.travel_details_complete
                from apps.accounts.approval_assignments import authorized
                row.can_route_decide=role_code(request.user)=='ADMIN' or any(authorized(request.user,'MOVEMENT',stage,stage,**movement_scope(row)) for stage in active_route_roles(row))
                if row.needs_travel_details:row.can_route_decide=False
                if row.can_route_decide and row.status=='RETURNED':row.status='PENDING_APPROVAL'
                row.approval_comment=render_to_string('personnel/_movement_approval_route.html',{'row':row})
        executor=role_code(request.user)!='OBSERVER' and service.is_executor(request.user,task)
        if executor and task.key.startswith('profile-resources:'):
            from .preparation import service_editor_allowed
            executor=service_editor_allowed(request.user,task.schedule if task.schedule_id else task.version)
        author=role_code(request.user)!='OBSERVER' and task.created_by_id==request.user.pk
        can_comment=role_code(request.user)!='OBSERVER' and (role_code(request.user)!='CEO' or executor or author)
        from .task_mail import can_resend,notice_for_task
        return render(request,'planning/task_detail.html',{
            'can_accept_price_remark':service.can_accept_price_remark(request.user,task),
            'submission_action_label':next_label,'task':task,'target_url':link(task),'movement_batch_approval':movement_batch,'movement_approval_rows':movement_rows,'personnel_departure_approval':task.key.startswith('personnel-movement-approval:'),'executor':executor,'author':author,'events':task.events.select_related('actor'),'children':service.visible(request.user).filter(estimate_id=task.estimate_id,kind='REMARK') if task.kind=='ESTIMATE' and task.estimate_id else service.visible(request.user).filter(parent=task),'can_comment':can_comment,'can_resend_email':can_resend(request.user,task),'email_notice':notice_for_task(task),'fact_completion_without_check':task.kind=='FACT' and task.assigned_to and role_code(task.assigned_to)=='DISPATCHER','fact_sections':[(key,LABELS[key]) for key in LABELS if key in required] if required else [('works','Работы'),('labor','Персонал'),('equipment','Техника'),('fuel','ГСМ')]})
    def post(self,request,pk):
        if role_code(request.user)=='OBSERVER':raise PermissionDenied
        task=get_object_or_404(service.visible(request.user),pk=pk)
        if task.kind=='PASS':return redirect(link(task))
        if (role_code(request.user)=='CEO' and task.created_by_id!=request.user.pk
                and not service.is_executor(request.user,task)):
            raise PermissionDenied
        action=request.POST.get('action');text=request.POST.get('text','')[:8000]
        try:
            if action=='take':service.take(request.user,task)
            elif action=='open':
                target=link(task)
                if not target:raise ValidationError('У задания нет связанного раздела для открытия.')
                own_assignment=task.assigned_to_id==request.user.pk
                available_role=not task.assigned_to_id and task.target_role in role_codes(request.user)
                unclaimed_estimate=task.kind=='ESTIMATE' and not task.estimate_id
                if task.status=='OPEN' and not task.started_at and not unclaimed_estimate and (own_assignment or available_role):
                    service.take(request.user,task)
                return redirect(target)
            elif action=='resend_email':
                from .task_mail import resend
                resend(request.user,task)
                messages.success(request,'Письмо по заданию поставлено на повторную отправку.')
                return redirect('planning:task_detail',pk=pk)
            elif action=='profile_done':
                if not task.key.startswith('profile-resources:') or not service.is_executor(request.user,task):raise PermissionDenied
                from .preparation import service_ready
                service_ready(request.user,task.schedule if task.schedule_id else task.version)
            elif action in {'comment','resolve','accept','reopen','cancel'}:service.discussion_action(request.user,task,action,text)
            elif action=='fact_done':service.complete_fact(request.user,task,request.POST.getlist('confirmed'))
            elif action=='claim':
                estimate=service.claim_estimate(request.user,task)
                return redirect('planning:estimate_review_detail',pk=estimate.pk)
            elif action=='launch':
                if task.kind!='SUBMISSION' or task.status!='OPEN' or not service.is_executor(request.user,task):raise PermissionDenied
                from .daily_schedule_approval import transition
                if task.key.startswith('smg-update:'):
                    from .smg_rebase import start
                    schedule=start(request.user,task)
                    return redirect('planning:daily_schedule_detail',pk=schedule.pk)
                if task.key.startswith('smg-apply:'):
                    from .daily_schedule import activate
                    activate(request.user,task.schedule)
                elif task.version_id and task.key.startswith('gpr-submit:'):
                    from .global_services import GlobalPlanService
                    GlobalPlanService.transition(task.version,request.user,'submit')
                else:
                    from .daily_schedule_approval import requires_approval
                    if requires_approval(task.schedule):transition(request.user,task.schedule,'submit')
                    else:
                        from .daily_schedule import activate
                        activate(request.user,task.schedule)
            elif action in {'approve','reject'}:
                with transaction.atomic():
                    task=service.visible(request.user).select_for_update().select_related('version','review','schedule_review').defer('version__snapshot','review__snapshot','schedule_review__snapshot').get(pk=pk)
                    if task.kind!='APPROVAL' or task.status!='OPEN' or not service.is_executor(request.user,task):raise PermissionDenied
                    if task.key.startswith('personnel-movement-approval:'):
                        from apps.personnel.models import MovementReviewRequest
                        from apps.personnel.departure_workflow import decide
                        row=get_object_or_404(MovementReviewRequest,pk=int(task.key.rsplit(':',1)[1]),company=request.user.company)
                        decide(request.user,row,action=='approve',text)
                        messages.success(request,'Решение сохранено; заявка передана на следующий этап.' if action=='approve' else 'Решение сохранено. Если доступен альтернативный согласующий, заявка останется у него.')
                        return redirect('planning:task_detail',pk=pk)
                    if task.key.startswith('personnel-recruitment-approval:'):
                        from apps.personnel.models import RecruitmentRequest
                        from apps.personnel.recruitment_request_workflow import decide,task_request_id
                        row=get_object_or_404(RecruitmentRequest,pk=task_request_id(task),company=request.user.company)
                        decide(request.user,row,action=='approve',text,stage=task.key.rsplit(':',1)[1])
                        messages.success(request,'Заявка согласована и передана дальше.' if action=='approve' else 'Заявка возвращена автору на доработку.')
                        return redirect('planning:task_detail',pk=pk)
                    from core.plan_approval import ROLE_ACTIONS
                    commands={**ROLE_ACTIONS,'CEO':'approve'}
                    if task.schedule_id:
                        from .daily_schedule_approval import transition
                        schedule=task.schedule
                        if schedule.status!='SUBMITTED' or not task.schedule_review_id or schedule.approval_round!=task.schedule_review.number:raise ValidationError('Раунд согласования СМГ уже изменился.')
                        transition(request.user,schedule,commands[task.target_role] if action=='approve' else 'reject',text)
                    else:
                        version=task.version
                        if version.status!='SUBMITTED' or version.approval_round!=task.review.number:raise ValidationError('Раунд согласования уже изменился.')
                        from .global_services import GlobalPlanService
                        GlobalPlanService.transition(version,request.user,commands[task.target_role] if action=='approve' else 'reject',text)
            elif action in {'movement_approve_selected','movement_reject_selected','movement_approve_all','movement_reject_all'}:
                if task.kind!='APPROVAL' or task.status!='OPEN' or not service.is_executor(request.user,task):raise PermissionDenied
                from apps.personnel.departure_workflow import decide_many
                approved='approve' in action;all_pending=action.endswith('_all')
                row_comments={key.removeprefix('comment_'):value[:4000] for key,value in request.POST.items()
                    if key.startswith('comment_')}
                count=decide_many(request.user,task,request.POST.getlist('selected'),approved,text,
                    all_pending=all_pending,comments=None if approved else row_comments)
                messages.success(request,f'Обработано сотрудников: {count}.')
                return redirect('planning:task_detail',pk=pk)
            else:raise ValidationError('Неизвестное действие.')
            messages.success(request,'Задание обновлено.')
        except ValidationError as e:messages.error(request,'; '.join(e.messages))
        return redirect('planning:task_detail',pk=pk)
