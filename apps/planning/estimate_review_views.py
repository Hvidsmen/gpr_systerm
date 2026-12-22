from decimal import Decimal
import hashlib
import json
from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.views import View
from core.permissions import require_roles,role_code,role_codes,ESTIMATOR,ESTIMATOR_HEAD,ESTIMATOR_ROLES
from apps.accounts.models import User
from apps.works.models import ProjectWork
from .models import EstimateReviewTask, GlobalPlanVersion, DailySchedule, WorkTaskEvent
from . import estimate_review as service, task_services


class AssignForm(forms.Form):
    manager=forms.ModelChoiceField(label='Руководитель проекта',queryset=User.objects.none())
    estimator=forms.ModelChoiceField(label='Сметчик',queryset=User.objects.none())
    def __init__(self,*args,company,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields['manager'].queryset=User.objects.filter(company=company,is_active=True,role__code__in=['MANAGER','SITE_CHIEF'])
        self.fields['estimator'].queryset=User.objects.filter(company=company,is_active=True,role__code='ESTIMATOR')


class EstimatorReassignForm(forms.Form):
    estimator=forms.ModelChoiceField(label='Ответственный сметчик',queryset=User.objects.none(),
        widget=forms.Select(attrs={'class':'form-select'}))
    def __init__(self,*args,company,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields['estimator'].queryset=User.objects.filter(
            company=company,is_active=True,role__code='ESTIMATOR').order_by('last_name','first_name','username')


class WorkChangeForm(forms.Form):
    price=forms.DecimalField(label='Цена за единицу, ₽',max_digits=12,decimal_places=2,min_value=0)
    effective_from=forms.DateField(label='Действует с',widget=forms.DateInput(attrs={'type':'date'}))
    reason=forms.CharField(label='Основание изменения цены',max_length=500)


class PriceBatchForm(forms.Form):
    effective_from=forms.DateField(label='Дата действия новых цен',widget=forms.DateInput(format='%Y-%m-%d',attrs={'type':'date','class':'form-control'}))
    reason=forms.CharField(label='Основание для изменённых цен',max_length=500,widget=forms.TextInput(attrs={'class':'form-control','placeholder':'Например, согласованная расценка по смете'}))
    snapshot=forms.CharField(widget=forms.HiddenInput)


def price_retry_key(task):
    return f'estimate-price-retry:{task.pk}'


def snapshot_digest(value):
    return hashlib.sha256((value or '').encode()).hexdigest()


def tasks(user):
    require_roles(user,{'ADMIN','PLANNER'} | ESTIMATOR_ROLES)
    q=EstimateReviewTask.objects.filter(company=user.company).select_related('assigned_to','version__construction_object__parent','schedule__construction_object__parent','schedule__source__construction_object').defer('version__snapshot','schedule__source__snapshot')
    from core.permissions import scope_queryset
    q=scope_queryset(q,user)
    codes=role_codes(user)
    return q.filter(assigned_to=user) if ESTIMATOR in codes and ESTIMATOR_HEAD not in codes and codes.isdisjoint({'ADMIN','PLANNER'}) else q


def mail_context(user, review):
    """Expose the active estimator task's repeat-email action on review pages."""
    from .task_mail import can_resend, notice_for_task
    if review.status=='OPEN':
        from .task_services import estimate_task
        task=estimate_task(review)
    else:
        task=review.work_tasks.filter(kind='ESTIMATE').order_by('-pk').first()
    return {
        'email_task': task,
        'can_resend_email': bool(task and can_resend(user, task)),
        'email_notice': notice_for_task(task) if task else None,
    }


class ReviewList(View):
    def get(self,request):
        query=tasks(request.user)
        codes=role_codes(request.user)
        mode=request.GET.get('status','active')
        if mode not in {'active','history'}:mode='active'
        active_count=query.filter(status='OPEN').count()
        history_count=query.exclude(status='OPEN').count()
        query=query.filter(status='OPEN') if mode=='active' else query.exclude(status='OPEN')
        query=query.order_by('-pk')
        for task in query:
            email = mail_context(request.user, task)
            task.can_resend_email = email['can_resend_email']
            task.email_notice = email['email_notice']
            task.can_reassign_estimator = not codes.isdisjoint({'ADMIN',ESTIMATOR_HEAD}) and task.status=='OPEN'
            task.can_delete_review = 'ADMIN' in codes and task.status=='OPEN'
        return render(request,'planning/estimate_reviews.html',{
            'tasks':query,'status':mode,
            'active_count':active_count,'history_count':history_count})

    @transaction.atomic
    def post(self,request):
        if request.POST.get('action')!='delete_review' or 'ADMIN' not in role_codes(request.user):
            raise PermissionDenied('Удалить задание проверки сметчика может только администратор.')
        review=get_object_or_404(tasks(request.user).select_for_update(),pk=request.POST.get('review_id'),status='OPEN')
        review.work_tasks.all().delete()
        review.delete()
        messages.success(request,'Задание проверки сметчика удалено. План и его данные сохранены.')
        return redirect('planning:estimate_review_list')


class ReviewAssign(View):
    def dispatch(self,request,*args,**kwargs):
        require_roles(request.user,{'ADMIN','PLANNER'})
        model=DailySchedule if kwargs['kind']=='smg' else GlobalPlanVersion
        self.obj=get_object_or_404(model.objects.defer('source__snapshot') if model==DailySchedule else model.objects.defer('snapshot'),pk=kwargs['pk'],company=request.user.company)
        return super().dispatch(request,*args,**kwargs)
    def get(self,request,**kwargs):
        return self.show(request,AssignForm(company=request.user.company))
    def show(self,request,form):
        return render(request,'planning/estimate_review_assign.html',{'form':form,'target':self.obj,'reviews':self.obj.estimate_reviews.select_related('assigned_to').order_by('-pk')})
    def post(self,request,**kwargs):
        form=AssignForm(request.POST,company=request.user.company)
        if form.is_valid():
            try:
                from .preparation import handoff
                handoff(request.user,self.obj,form.cleaned_data['manager'],form.cleaned_data['estimator'])
                task=self.obj.estimate_reviews.order_by('-pk').first()
                return redirect('planning:estimate_review_detail',pk=task.pk)
            except ValidationError as e:form.add_error(None,e)
        return self.show(request,form)


def can_review(user,task,obj):
    codes=role_codes(user)
    allowed='ADMIN' in codes or ESTIMATOR_HEAD in codes or ESTIMATOR in codes and task.assigned_to_id==user.pk
    return allowed and task.status=='OPEN' and obj.status in {'DRAFT','REJECTED','SUBMITTED','APPROVED','APPLIED'}


def review_rows(task,obj):
    works=list(ProjectWork.objects.filter(company_id=task.company_id,pk__in=service.work_ids(obj)).select_related('section__construction_object','complex_object','load_profile').prefetch_related('items__load_profile__items','load_profile__items','price_history'))
    start,end=service.review_period(obj)
    from django.db.models import Sum
    quantities=dict(service.review_allocations(obj).values('work_id').annotate(total=Sum('quantity')).values_list('work_id','total')) if isinstance(obj,GlobalPlanVersion) else {}
    completed_valid=service.check_valid(obj,task)
    revisions=service.review_revisions(works,start)
    signed_rows = {}
    if isinstance(obj,GlobalPlanVersion) and not completed_valid:
        signed_rows = {work.pk: [] for work in works if task.decisions.get(str(work.pk),{}).get('approved')}
        if signed_rows:
            rows = service.review_allocations(obj).filter(work_id__in=signed_rows.keys()).order_by('month','pk')
            for row in rows.values():
                signed_rows[row['work_id']].append(row)
    for work in works:
        work.review_decision=task.decisions.get(str(work.pk),{})
        work.review_valid=work.review_decision.get('approved') and (completed_valid or work.review_decision.get('signature')==service.decision_signature(
            work,obj,allocations=signed_rows.get(work.pk),prices=work.price_history.all()))
        work.review_status='checked' if work.review_valid else 'rejected' if work.review_decision.get('approved') is False else 'pending'
        work.review_price,work.review_price_source,_effective,work.review_price_history,work.review_price_transferred=service.price_for_review(work,start,revisions=revisions)
        work.review_quantity=quantities.get(work.pk,Decimal(0)) if isinstance(obj,GlobalPlanVersion) else None
    works.sort(key=lambda work:(bool(work.review_valid),work.section.name.casefold(),work.name.casefold(),work.pk))
    return works,start,end


def price_remarks_html(user, task):
    if task.status != 'OPEN':
        return ''
    ids = list(task_services.open_price_remarks(task).order_by().values_list('pk', flat=True))
    if not ids:
        return ''
    # A reassigned reviewer may not have access to the previous author's tasks.
    remarks = list(task_services.visible(user).filter(pk__in=ids).select_related(
        'assigned_to', 'created_by', 'work',
    ).order_by('pk'))
    waiting = [remark for remark in remarks if remark.status == 'IN_REVIEW']
    if waiting:
        # Show the latest handoff, even if a later comment has been added.
        handoffs = WorkTaskEvent.objects.filter(
            company_id=task.company_id, task_id__in=[r.pk for r in waiting],
            action=waiting[0].get_status_display(),
        ).order_by('pk')
        last_handoff = {event.task_id: event for event in handoffs}
        editable = can_review(user, task, service.target(task))
        for remark in waiting:
            remark.handoff = last_handoff.get(remark.pk)
            remark.can_accept = editable and task_services.can_accept_price_remark(user, remark)
    return render_to_string('planning/_estimate_price_remarks.html', {
        'waiting': waiting, 'pending': [remark for remark in remarks if remark.status == 'OPEN'],
        'total': len(ids), 'hidden_count': len(ids) - len(remarks),
    })


def live_state(user,task):
    task=get_object_or_404(tasks(user),pk=task.pk);obj=service.target(task)
    works,start,end=review_rows(task,obj);editable=can_review(user,task,obj)
    return {'task_status':task.status,'task_label':task.get_status_display(),'can_review':editable,
        'remarks_html':price_remarks_html(user,task),
        'snapshot':service.price_edit_token(user,task) if editable else '',
        'checked':sum(bool(work.review_valid) for work in works),'total':len(works),
        'rows':[{'id':work.pk,'price':str(work.review_price),'status':work.review_status,'comment':work.review_decision.get('comment',''),'history':[{'date':row.effective_from.strftime('%d.%m.%Y'),'price':str(row.price),'reason':row.reason} for row in work.review_price_history]} for work in works]}


class ReviewDetail(View):
    def get(self,request,pk):
        task=get_object_or_404(tasks(request.user),pk=pk)
        if request.GET.get('live')=='1':return JsonResponse({'ok':True,'review':live_state(request.user,task)})
        return self.show(request,task)

    def show(self,request,task,estimator_form=None):
        obj=service.target(task);works,start,end=review_rows(task,obj)
        from .estimate_review_tree import hierarchy
        editable=can_review(request.user,task,obj)
        form=PriceBatchForm(initial={'effective_from':start,'snapshot':service.price_edit_token(request.user,task) if editable else ''})
        codes=role_codes(request.user)
        can_reassign=not codes.isdisjoint({'ADMIN',ESTIMATOR_HEAD}) and task.status=='OPEN'
        if can_reassign and estimator_form is None:
            estimator_form=EstimatorReassignForm(company=request.user.company,initial={'estimator':task.assigned_to_id})
        last_change = WorkTaskEvent.objects.filter(
            company_id=task.company_id, task__estimate=task, task__kind='ESTIMATE',
            action='Изменения работ ГПР',
        ).order_by('-pk').first() if task.version_id else None
        return render(request,'planning/estimate_review_detail.html',{
            'remarks_html':price_remarks_html(request.user,task),
            'last_change': last_change,
            'task':task,'works':works,'review_tree':hierarchy(works),'review_object':obj.construction_object,
            'review_start':start,'review_end':end,'sections':sorted({work.section.name for work in works}),
            'checked_count':sum(bool(work.review_valid) for work in works),'total_count':len(works),
            'pending_count':sum(not bool(work.review_valid) for work in works),'can_review':editable,
            'can_reassign_estimator':can_reassign,'estimator_reassign_form':estimator_form,
            'reviewing_as_estimator_head':ESTIMATOR_HEAD in codes and task.assigned_to_id!=request.user.pk,
            'price_batch_form':form,'events':task.events.select_related('actor').order_by('-pk'),
            **mail_context(request.user, task)})

    def post(self,request,pk):
        task=get_object_or_404(tasks(request.user),pk=pk);action=request.POST.get('action');work_id=request.POST.get('work_id')
        ajax=request.headers.get('X-Requested-With')=='XMLHttpRequest'
        if action=='resend_email':
            email=mail_context(request.user,task)
            if not email['can_resend_email']:raise PermissionDenied('Повторная отправка письма недоступна.')
            try:
                from .task_mail import resend
                resend(request.user,email['email_task'])
            except ValidationError as exc:
                messages.error(request,'; '.join(exc.messages))
            else:
                messages.success(request,'Письмо сметчику поставлено на повторную отправку.')
            return redirect('planning:estimate_review_detail',pk=task.pk)
        if action=='reassign_estimator':
            if role_codes(request.user).isdisjoint({'ADMIN',ESTIMATOR_HEAD}) or task.status!='OPEN':
                raise PermissionDenied('Сменить ответственного сметчика может администратор или руководитель сметчиков активной проверки.')
            form=EstimatorReassignForm(request.POST,company=request.user.company)
            if not form.is_valid():return self.show(request,task,form)
            previous=task.assigned_to
            task=service.assign(request.user,service.target(task),form.cleaned_data['estimator'])
            if previous.pk==task.assigned_to_id:
                messages.info(request,'Этот сметчик уже отвечает за проверку.')
            else:
                messages.success(request,f'Ответственный сметчик изменён: {task.assigned_to.full_name}. Задание и уведомление переназначены.')
            return redirect('planning:estimate_review_detail',pk=task.pk)
        if action not in {'save_prices','bulk_approve','approve','reject','work_approve','work_reject','change','accept_remark'}:
            raise PermissionDenied('В проверке сметчика можно изменять и подтверждать только цены.')
        if request.POST.get('name') or request.POST.get('item_id') or request.POST.get('recommended_work'):
            raise PermissionDenied('Название, состав и замены работ недоступны в проверке цен.')
        try:
            if action=='accept_remark':
                remark_id = forms.IntegerField(min_value=1, max_value=2**63-1).clean(request.POST.get('remark_id'))
                task_services.accept_price_remark(request.user, task, remark_id)
                message = f'Замечание №{remark_id} принято и закрыто.'
            elif action=='save_prices':
                form=PriceBatchForm(request.POST)
                if not form.is_valid():return JsonResponse({'ok':False,'message':'Заполните дату и основание для изменённых цен.','errors':form.errors.get_json_data()},status=400)
                try:changes=json.loads(request.POST.get('changes','[]'))
                except (ValueError,TypeError):raise ValidationError('Не удалось прочитать изменённые цены.')
                retry=request.session.pop(price_retry_key(task),None)
                if (retry and retry.get('actor')==request.user.pk and
                        retry.get('snapshot')==snapshot_digest(form.cleaned_data['snapshot']) and
                        retry.get('state')==service.signature(service.target(task),works_only=True)):
                    # The previous response warned about a real conflict.  A
                    # second explicit click accepts the values still visible
                    # in this browser, including on pages with older JS.
                    form.cleaned_data['snapshot']=service.price_edit_token(request.user,task)
                count=service.change_prices(request.user,task,changes,**form.cleaned_data)
                message=f'Цены сохранены: {count}.'
            elif action=='bulk_approve':
                count=service.review_selected(request.user,task,request.POST.getlist('selected'));message=f'Цены подтверждены: {count}.'
            elif action in {'approve','reject'}:
                service.finish(request.user,task,action=='approve',request.POST.get('comment',''));message='Проверка цен завершена.' if action=='approve' else 'Проверка возвращена на доработку.'
            elif action=='work_approve':
                service.review_work(request.user,task,work_id,True,request.POST.get('comment',''));message='Цена подтверждена.'
            elif action=='work_reject':
                from .plan_ownership import responsible_planner
                planner=responsible_planner(task.schedule if task.schedule_id else task.version)
                if not planner:raise ValidationError('Сначала назначьте плану ответственного планировщика.')
                task_services.create_remark(request.user,task,planner,'Уточнить цену работы',request.POST.get('comment',''),work_id=work_id);message='Замечание по цене направлено планировщику.'
            else:
                form=WorkChangeForm(request.POST)
                if not form.is_valid():return JsonResponse({'ok':False,'message':'Проверьте цену, дату и основание.','errors':form.errors.get_json_data()},status=400)
                service.change(request.user,task,work_id,**form.cleaned_data);message='Цена сохранена.'
        except service.PriceSnapshotConflict as exc:
            state=service.signature(service.target(task),works_only=True)
            request.session[price_retry_key(task)]={'actor':request.user.pk,
                'snapshot':snapshot_digest(request.POST.get('snapshot')),'state':state}
            return JsonResponse({'ok':False,'message':'; '.join(exc.messages),'errors':{},'retry':True,
                'snapshot':service.price_edit_token(request.user,task)},status=409)
        except ValidationError as exc:
            if ajax or action=='save_prices':
                errors={key:[{'message':str(text)} for text in value] for key,value in exc.message_dict.items()} if hasattr(exc,'message_dict') else {}
                result={'ok':False,'message':'; '.join(exc.messages),'errors':errors}
                if action in {'approve','accept_remark'}:
                    result['remarks_html']=price_remarks_html(request.user,task)
                return JsonResponse(result,status=400)
            messages.error(request,'; '.join(exc.messages))
        else:
            if ajax or action=='save_prices':return JsonResponse({'ok':True,'message':message,'review':live_state(request.user,task)})
            messages.success(request,message)
        return redirect('planning:estimate_review_detail',pk=task.pk)
