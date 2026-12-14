from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError, PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError,transaction
from django.db.models import Count,Q, Prefetch
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_GET
from core.permissions import require_roles, role_code
from apps.projects.models import ConstructionObject
from apps.resources.models import Employee,Position
from .models import (RecruitmentRequest,RecruitmentCandidate,RecruitmentSpecialist,ArrivalPreparation,CandidateDocument,
    TalentPoolCandidate,TalentPoolStageEvent,TalentPoolDocument,MovementReviewRequest,Camp)
from . import recruitment as service
from .recruitment_forms import (RequestForm,CandidateForm,ArrivalForm,RevisionForm,ReasonForm,TalentPoolForm,
    TalentPoolImportForm,ReserveCandidateForm,BulkArrivalCommonForm,BulkArrivalRowForm,RecruiterAssignmentForm,RecruitmentSpecialistForm,
    ClosureReasonForm)
from .recruitment_models import POOL_UNAVAILABLE_STAGES,RECRUITMENT_APPROVAL_FLOW
from .recruitment_stage_flow import (WorkingDayCalendar,advance as advance_approval_stage,
    return_to_stage as return_approval_stage,stage_status)
from .recruitment_employment import (REVIEW_KEY,employment_confirmed,link_candidate,remove_employee_from_other_reviews,
    review_employee_ids,review_employees)


FUNNEL_GROUPS=[
    ('selected','Магазин',{'SELECTED','READY'}),
    ('review','На рассмотрении',{'NEW','SCREENING','HR_INTERVIEW','MANAGER_APPROVAL'}),
    ('security','На СБ',{'SECURITY_CHECK'}),
    ('security_rejected','Не согласован СБ',{'SECURITY_REJECTED'}),
    ('medical','На МК',{'MEDICAL_DOCUMENTS'}),
    ('medical_rejected','Не прошёл МК (по состоянию здоровья)',{'MEDICAL_REJECTED'}),
    ('pass','На пропуске',{'PASS_PROCESSING'}),
    ('pass_rejected','Отказ в пропуске',{'PASS_REJECTED'}),
    ('ready','Готов к заезду',{'READY'}),
    ('transferred','Поставлены на заезд',{'TRANSFERRED'}),
    ('arrived','Заехали',{'ARRIVED'}),
    ('not_arrived','Не заехали',{'ARRIVAL_APPROVED','NO_SHOW'}),
    ('employed','Трудоустроены',{'EMPLOYED'}),
    ('dismissed','Уволены',{'DISMISSED'}),
    ('rejected','Отказники',{'REJECTED','WITHDRAWN','NOT_REQUIRED'}),
    ('blacklist','Черный список',{'BLACKLIST'}),
]

STORE_APPROVAL_STAGES={'NEW','SCREENING','HR_INTERVIEW','MANAGER_APPROVAL','SECURITY_CHECK','MEDICAL_DOCUMENTS','PASS_PROCESSING'}


def _needs_employment_review(row):
    source=row.get('source_data') if isinstance(row,dict) else row.source_data
    return bool((source or {}).get(REVIEW_KEY,{}).get('employee_ids'))


def _in_funnel_group(row,value,stages):
    stage=row['stage'];security_approved=bool(row.get('security_approved'))
    if value=='review':return stage in stages and not security_approved
    if value=='selected':return stage in stages or security_approved and stage in STORE_APPROVAL_STAGES
    return stage in stages or (value=='employed' and _needs_employment_review(row))


def _position_name(value):return ' '.join((value or '').split())


def _position_funnel_summary(candidate_rows,request_rows,application_rows):
    """Compare the vacancy plan with one current funnel card per person."""
    result={};canonical_by_name={};latest_application={};stage_labels=dict(TalentPoolCandidate._meta.get_field('stage').choices)
    def ensure(key,label):
        if key not in result:
            result[key]={'position':label or 'Должность не указана','request_count':0,'required':0,'candidate_count':0,
                'counts':{value:0 for value,_,_ in FUNNEL_GROUPS},'people':[],'matched':key[0]=='position'}
        return result[key]
    for row in request_rows:
        label=_position_name(row['position_ref__name'] or row['position'])
        key=('position',row['position_ref_id']) if row['position_ref_id'] else ('name',label.casefold())
        if label:canonical_by_name.setdefault(label.casefold(),key)
        item=ensure(key,label);item['request_count']+=1;item['required']+=row['quantity']
    for row in application_rows:latest_application.setdefault(row['pool_candidate_id'],row)
    group_positions={value:set() for value,_,_ in FUNNEL_GROUPS};all_positions=set()
    for row in candidate_rows:
        application=latest_application.get(row['pk'])
        current_employment_position=row['stage'] in {'EMPLOYED','DISMISSED'} and (
            row['position_id'] or _position_name((row['source_data'] or {}).get('position','')))
        if application and not current_employment_position:
            position_id=application['request__position_ref_id'];label=_position_name(application['request__position_ref__name'] or application['request__position'])
        else:
            position_id=row['position_id'];label=_position_name(row['position__name'] or (row['source_data'] or {}).get('position',''))
        key=('position',position_id) if position_id else canonical_by_name.get(label.casefold(),('name',label.casefold()))
        item=ensure(key,label);item['candidate_count']+=1
        item['people'].append({'pk':row['pk'],'full_name':row['full_name'],'stage':row['stage'],'stage_label':stage_labels[row['stage']],
            'source_data':row['source_data'],'security_approved':row['security_approved'],
            'duplicate_candidates':row.get('duplicate_candidates',[]),
            'stage_sla':row.get('stage_sla',{'managed':False}),
            'construction_object':(application['request__construction_object__name'] if application else
                row['construction_object__name'] or (row['source_data'] or {}).get('construction_site','')),
            'request_id':application['request_id'] if application else None,
            'request_position':application['request__position'] if application else '',
            'request_object':application['request__construction_object__name'] if application else '',
            'arrival_request_id':row.get('arrival_request_id'),'arrival_status':row.get('arrival_status','')})
        if label:all_positions.add(key)
        for value,_,stages in FUNNEL_GROUPS:
            if _in_funnel_group(row,value,stages):
                item['counts'][value]+=1
                if label:group_positions[value].add(key)
    rows=[]
    for item in result.values():
        item['groups']=[{'value':value,'count':item['counts'][value]} for value,_,_ in FUNNEL_GROUPS]
        item['gap']=max(0,item['required']-item['candidate_count'])
        item['people'].sort(key=lambda person:person['full_name'].casefold())
        rows.append(item)
    rows.sort(key=lambda item:(item['position']=='Должность не указана',item['position'].casefold()))
    return rows,len(all_positions),{value:len(keys) for value,keys in group_positions.items()}


def requests_for(user):
    return RecruitmentRequest.objects.filter(company=user.company).select_related('construction_object','camp','assigned_to','created_by').prefetch_related(
        Prefetch('candidates',queryset=RecruitmentCandidate.objects.select_related('arrival__actual_stay').prefetch_related('documents')))


def context(user):
    role=role_code(user)
    pool=TalentPoolCandidate.objects.filter(company=user.company,archived_at__isnull=True).aggregate(
        all=Count('pk'),ready=Count('pk',filter=Q(stage='TRANSFERRED')))
    counts={'requests':RecruitmentRequest.objects.filter(company=user.company,cancelled_at__isnull=True,
        completed_at__isnull=True,closed_at__isnull=True).count(),
        'funnel':pool['all'],'ready':pool['ready'],
        'specialists':RecruitmentSpecialist.objects.filter(company=user.company,is_active=True).count()}
    return {'personnel_section':'recruitment','request_only':role==service.RECRUITMENT_REQUESTER,
        'can_dispatch':role in service.REQUESTERS,'can_recruit':role in service.RECRUIT,
        'can_prepare_arrivals':role in service.ARRIVAL_PROCESSORS,
        'can_administer_pool':role=='ADMIN','recruitment_counts':counts}


def error(form,exc):form.add_error(None,'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Данные изменились одновременно с вашим вводом. Обновите страницу.')


@login_required
@require_GET
def specialist_list(request):
    require_roles(request.user,service.READ)
    rows=RecruitmentSpecialist.objects.filter(company=request.user.company).select_related('user').annotate(
        candidate_count=Count('candidates',distinct=True))
    query=request.GET.get('q','').strip()
    if query:
        rows=rows.filter(Q(name__icontains=query)|Q(user__username__icontains=query)|
            Q(user__first_name__icontains=query)|Q(user__last_name__icontains=query))
    state=request.GET.get('state','active')
    if state=='active':rows=rows.filter(is_active=True)
    elif state=='inactive':rows=rows.filter(is_active=False)
    linked=request.GET.get('linked','all')
    if linked=='yes':rows=rows.filter(user__isnull=False)
    elif linked=='no':rows=rows.filter(user__isnull=True)
    sort=request.GET.get('sort','name')
    if sort=='candidates':rows=rows.order_by('-candidate_count','name','pk')
    else:sort='name';rows=rows.order_by('name','pk')
    page=Paginator(rows,50).get_page(request.GET.get('page'))
    online_cutoff=timezone.now()-timedelta(minutes=5)
    for specialist in page.object_list:
        specialist.is_online=bool(specialist.user_id and specialist.user.is_active and
            specialist.user.last_seen_at and specialist.user.last_seen_at>=online_cutoff)
    params=request.GET.copy();params.pop('page',None)
    return render(request,'personnel/recruitment_specialists.html',{**context(request.user),'rows':page.object_list,'page':page,
        'pagination_query':params.urlencode(),'query':query,'state':state,'linked':linked,'sort':sort,
        'can_manage_specialists':role_code(request.user) in service.ASSIGN})


@login_required
@require_http_methods(['GET','POST'])
def specialist_edit(request,pk=None):
    require_roles(request.user,service.ASSIGN)
    queryset=RecruitmentSpecialist.objects.filter(company=request.user.company)
    row=get_object_or_404(queryset,pk=pk) if pk else RecruitmentSpecialist(company=request.user.company)
    form=RecruitmentSpecialistForm(request.POST if request.method=='POST' else None,company=request.user.company,instance=row)
    if request.method=='POST' and form.is_valid():
        try:form.save()
        except IntegrityError:form.add_error('name','Такой рекрутер уже есть в справочнике.')
        else:
            messages.success(request,'Рекрутер сохранён в справочнике.')
            return redirect('personnel:recruitment_specialists')
    return render(request,'personnel/recruitment_specialist_form.html',{**context(request.user),'form':form,'row':row})


@login_required
@require_POST
def specialist_delete(request,pk):
    require_roles(request.user,service.ASSIGN)
    row=get_object_or_404(RecruitmentSpecialist,company=request.user.company,pk=pk)
    name=row.name;candidate_count=row.candidates.count()
    if candidate_count:
        row.is_active=False;row.save(update_fields=['is_active','updated_at'])
        message=f'Рекрутер «{name}» перенесён в неактивные: с ним связано карточек кандидатов — {candidate_count}.'
    else:
        row.delete();message=f'Рекрутер «{name}» удалён.'
    messages.success(request,message)
    return redirect('personnel:recruitment_specialists')


@login_required
@require_POST
def specialist_bulk_delete(request):
    require_roles(request.user,service.ASSIGN)
    try:ids=sorted({int(value) for value in request.POST.getlist('selected')})
    except (TypeError,ValueError):ids=[]
    if not ids:
        messages.error(request,'Выберите хотя бы одного рекрутера.')
        return redirect('personnel:recruitment_specialists')
    with transaction.atomic():
        rows=list(RecruitmentSpecialist.objects.select_for_update().filter(company=request.user.company,pk__in=ids))
        if len(rows)!=len(ids):raise PermissionDenied('Одна из выбранных записей рекрутеров недоступна.')
        action=request.POST.get('action','delete')
        selected=RecruitmentSpecialist.objects.filter(company=request.user.company,pk__in=ids)
        if action in {'activate','deactivate'}:
            selected.update(is_active=action=='activate',updated_at=timezone.now())
            message=('Активировано' if action=='activate' else 'Перенесено в неактивные')+f' рекрутеров: {len(rows)}.'
        elif action=='delete':
            used_ids=set(TalentPoolCandidate.objects.filter(company=request.user.company,responsible_hr_id__in=ids).values_list(
                'responsible_hr_id',flat=True))
            unused=[row.pk for row in rows if row.pk not in used_ids]
            if used_ids:selected.filter(pk__in=used_ids).update(is_active=False,updated_at=timezone.now())
            if unused:selected.filter(pk__in=unused).delete()
            message=f'Удалено неиспользуемых рекрутеров: {len(unused)}.'
            if used_ids:message+=f' Используемые записи перенесены в неактивные: {len(used_ids)}.'
        else:raise ValidationError('Неизвестное массовое действие.')
    messages.success(request,message)
    return redirect('personnel:recruitment_specialists')


@login_required
@require_GET
def request_list(request,recruitment_page='bank'):
    require_roles(request.user,service.READ)
    recruitment_page=recruitment_page if recruitment_page in {'requests','ready'} else 'bank'
    def selected_ids(name):
        return sorted({int(value) for value in request.GET.getlist(name) if value.isdigit()})
    selected_position_ids=selected_ids('position');selected_camp_ids=selected_ids('camp')
    selected_object_ids=selected_ids('project')
    company_requests=RecruitmentRequest.objects.filter(company=request.user.company)
    request_stats=company_requests.aggregate(
        active=Count('pk',filter=Q(cancelled_at__isnull=True,completed_at__isnull=True,closed_at__isnull=True)),
        unassigned=Count('pk',filter=Q(cancelled_at__isnull=True,completed_at__isnull=True,closed_at__isnull=True,assigned_to__isnull=True)),
        overdue=Count('pk',filter=Q(cancelled_at__isnull=True,completed_at__isnull=True,closed_at__isnull=True,required_on__lt=timezone.localdate())),
        completed=Count('pk',filter=Q(cancelled_at__isnull=True)&(
            Q(completed_at__isnull=False)|Q(closed_at__isnull=False)),distinct=True),
    )
    rows=requests_for(request.user)
    query=request.GET.get('q','').strip()
    if query:rows=rows.filter(Q(position__icontains=query)|Q(construction_object__name__icontains=query)|Q(camp__name__icontains=query)|Q(candidates__full_name__icontains=query)).distinct()
    if selected_position_ids:
        rows=rows.filter(Q(position_ref_id__in=selected_position_ids)|Q(candidates__pool_candidate__position_id__in=selected_position_ids)).distinct()
    if selected_object_ids:
        rows=rows.filter(Q(construction_object_id__in=selected_object_ids)|Q(candidates__pool_candidate__construction_object_id__in=selected_object_ids)).distinct()
    if selected_camp_ids:rows=rows.filter(Q(camp_id__in=selected_camp_ids)|Q(candidates__pool_candidate__camp_id__in=selected_camp_ids)).distinct()
    only_mine=request.GET.get('mine')=='1'
    if only_mine:rows=rows.filter(assigned_to=request.user)
    state=request.GET.get('state','active')
    if state=='cancelled':rows=rows.filter(cancelled_at__isnull=False)
    elif state=='completed':rows=rows.filter(cancelled_at__isnull=True).filter(
        Q(completed_at__isnull=False)|Q(closed_at__isnull=False)).distinct()
    elif state!='all':rows=rows.filter(cancelled_at__isnull=True,completed_at__isnull=True,closed_at__isnull=True)
    plan_rows=list(rows.values('position_ref_id','position_ref__name','position','quantity'))
    page=Paginator(rows,30).get_page(request.GET.get('page'))
    for row in page:row.progress=service.progress(row)
    applications=RecruitmentCandidate.objects.select_related('request__construction_object','arrival__movement_request').order_by('-created_at','-pk')
    candidates=TalentPoolCandidate.objects.filter(company=request.user.company).select_related(
        'position','construction_object','camp','base_city','responsible_hr','employed_employee','pass_ready_by').prefetch_related(
        Prefetch('vacancy_candidates',queryset=applications))
    if query:candidates=candidates.filter(Q(full_name__icontains=query)|Q(phone__icontains=query)|
        Q(vacancy_candidates__request__position__icontains=query)|Q(vacancy_candidates__request__construction_object__name__icontains=query)).distinct()
    if selected_position_ids:
        candidates=candidates.filter(Q(position_id__in=selected_position_ids)|
            Q(vacancy_candidates__request__position_ref_id__in=selected_position_ids)).distinct()
    if selected_object_ids:
        candidates=candidates.filter(Q(construction_object_id__in=selected_object_ids)|
            Q(vacancy_candidates__request__construction_object_id__in=selected_object_ids)).distinct()
    if selected_camp_ids:candidates=candidates.filter(camp_id__in=selected_camp_ids)
    if only_mine:
        candidates=candidates.filter(
            Q(responsible_hr__user=request.user)|
            Q(vacancy_candidates__request_id__in=rows.values('pk'))|
            Q(created_by=request.user,responsible_hr__isnull=True)
        ).distinct()
    stage_options=list(TalentPoolCandidate._meta.get_field('stage').choices)
    valid_stages={value for value,_ in stage_options}
    selected_stage_values=sorted({value for value in request.GET.getlist('stage') if value in valid_stages})
    if recruitment_page!='bank':selected_stage_values=[]
    if selected_stage_values:candidates=candidates.filter(stage__in=selected_stage_values)
    pool_state=request.GET.get('pool_state','active')
    pool_state=pool_state if pool_state in {'active','archived','all'} else 'active'
    if recruitment_page=='bank':
        if pool_state=='archived':candidates=candidates.filter(archived_at__isnull=False)
        elif pool_state!='all':candidates=candidates.filter(archived_at__isnull=True)
    else:candidates=candidates.filter(archived_at__isnull=True)
    if recruitment_page=='ready':candidates=candidates.filter(stage='TRANSFERRED')
    candidate_rows=list(candidates.values('pk','company_id','full_name','phone','stage','stage_started_at','security_approved',
        'position_id','position__name','construction_object__name','source_data'))
    duplicate_map=service.duplicate_candidate_map(request.user.company)
    for candidate_row in candidate_rows:candidate_row['duplicate_candidates']=duplicate_map.get(candidate_row['pk'],[])
    work_calendar=WorkingDayCalendar(request.user.company_id)
    for candidate_row in candidate_rows:candidate_row['stage_sla']=stage_status(candidate_row,calendar=work_calendar)
    candidate_ids=[row['pk'] for row in candidate_rows]
    if recruitment_page=='ready':
        active_arrivals=MovementReviewRequest.objects.filter(company=request.user.company,kind='ARRIVAL').exclude(
            status='CANCELLED').filter(Q(pool_candidate_id__in=candidate_ids)|
                Q(recruitment_arrival__candidate__pool_candidate_id__in=candidate_ids)).order_by('-created_at','-pk').values(
                    'pk','pool_candidate_id','status','recruitment_arrival__candidate__pool_candidate_id')
        arrival_by_pool={}
        for arrival in active_arrivals:
            pool_id=arrival['pool_candidate_id'] or arrival['recruitment_arrival__candidate__pool_candidate_id']
            arrival_by_pool.setdefault(pool_id,arrival)
        for row in candidate_rows:
            arrival=arrival_by_pool.get(row['pk'])
            if arrival:row.update(arrival_request_id=arrival['pk'],arrival_status=arrival['status'])
        plan_rows=list(rows.filter(candidates__pool_candidate_id__in=candidate_ids).distinct().values(
            'position_ref_id','position_ref__name','position','quantity'))
    application_rows=list(RecruitmentCandidate.objects.filter(company=request.user.company,pool_candidate_id__in=candidate_ids).order_by(
        'pool_candidate_id','-created_at','-pk').values('pool_candidate_id','request_id','request__position_ref_id','request__position_ref__name',
            'request__position','request__construction_object__name'))
    position_summary,candidate_position_count,group_position_counts=_position_funnel_summary(candidate_rows,plan_rows,application_rows)
    candidate_total=len(candidate_rows)
    selected_group='' if recruitment_page=='ready' else request.GET.get('candidate_stage','')
    selected_definition=next(((value,stages) for value,_,stages in FUNNEL_GROUPS if value==selected_group),None)
    if selected_definition is not None:
        position_summary=[position for position in position_summary if any(_in_funnel_group(person,*selected_definition) for person in position['people'])]
    position_sort=request.GET.get('position_sort','name')
    if position_sort=='need':position_summary.sort(key=lambda item:(-item['gap'],item['position'].casefold()))
    elif position_sort=='activity':position_summary.sort(key=lambda item:(-item['candidate_count'],item['position'].casefold()))
    else:position_sort='name';position_summary.sort(key=lambda item:(item['position']=='Должность не указана',item['position'].casefold()))
    unmatched_position_count=sum(not position['matched'] for position in position_summary)
    position_paginator=Paginator(position_summary,25)
    position_page=position_paginator.get_page(request.GET.get('position_page'))
    position_summary=list(position_page.object_list)
    opened_people=False
    for position in position_summary:
        position['visible_people']=[person for person in position['people'] if selected_definition is None or _in_funnel_group(person,*selected_definition)]
        position['visible_count']=len(position['visible_people'])
        position['open_people']=bool(position['visible_people']) and not opened_people
        if position['open_people']:opened_people=True
    groups=[]
    for value,label,stages in FUNNEL_GROUPS:
        groups.append({'value':value,'label':label,'count':sum(_in_funnel_group(row,value,stages) for row in candidate_rows),
            'position_count':group_position_counts[value],'active':selected_group==value})
    params=request.GET.copy();params.pop('page',None)
    funnel_params=request.GET.copy();funnel_params.pop('candidate_stage',None);funnel_params.pop('candidate_page',None);funnel_params.pop('position_page',None);funnel_params.pop('page',None)
    position_params=request.GET.copy();position_params.pop('position_page',None);position_params.pop('page',None)
    position_sort_params=request.GET.copy();position_sort_params.pop('position_sort',None);position_sort_params.pop('position_page',None);position_sort_params.pop('page',None)
    position_options=Position.objects.filter(company=request.user.company).order_by('name','pk')
    camp_options=Camp.objects.filter(company=request.user.company).order_by('name','pk')
    object_rows=list(ConstructionObject.objects.filter(company=request.user.company).select_related('project','parent').order_by('project__name','name','pk'))
    objects_by_id={row.pk:row for row in object_rows};object_options=[]
    for row in object_rows:
        names=[row.name];parent_id=row.parent_id;seen={row.pk}
        while parent_id and parent_id not in seen and parent_id in objects_by_id:
            seen.add(parent_id);parent=objects_by_id[parent_id];names.append(parent.name);parent_id=parent.parent_id
        object_options.append({'pk':row.pk,'label':f'{row.project.name} → {" → ".join(reversed(names))}'})
    return render(request,'personnel/recruitment_list.html',{**context(request.user),'page':page,'filter_query':query,'filter_state':state,
        'recruitment_page':recruitment_page,
        'request_stats':request_stats,
        'pagination_query':params.urlencode(),'funnel_groups':groups,'candidate_stage':selected_group,
        'candidate_total':candidate_total,'candidate_position_count':candidate_position_count,'position_summary':position_summary,
        'position_page':position_page,'position_query':position_params.urlencode(),'position_sort':position_sort,
        'position_sort_query':position_sort_params.urlencode(),'unmatched_position_count':unmatched_position_count,
        'position_options':position_options,
        'camp_options':camp_options,'object_options':object_options,'selected_position_ids':selected_position_ids,
        'selected_camp_ids':selected_camp_ids,'selected_object_ids':selected_object_ids,'funnel_query':funnel_params.urlencode(),
        'stage_options':stage_options,'selected_stage_values':selected_stage_values,
        'pool_state':pool_state,'funnel_table_colspan':4+len(groups)})


@login_required
@require_GET
def pool_list(request):
    require_roles(request.user,service.READ)
    applications=RecruitmentCandidate.objects.select_related('request__construction_object','arrival__movement_request').order_by('-created_at','-pk')
    rows=TalentPoolCandidate.objects.filter(company=request.user.company,archived_at__isnull=True).select_related(
        'position','construction_object','camp','base_city','responsible_hr','employed_employee','pass_ready_by').prefetch_related(
            Prefetch('vacancy_candidates',queryset=applications))
    query=request.GET.get('q','').strip()
    if query:rows=rows.filter(Q(full_name__icontains=query)|Q(phone__icontains=query))
    stage=request.GET.get('stage','')
    if stage in dict(TalentPoolCandidate._meta.get_field('stage').choices):rows=rows.filter(stage=stage)
    def selected_ids(name):return sorted({int(value) for value in request.GET.getlist(name) if value.isdigit()})
    selected_position_ids=selected_ids('position');selected_camp_ids=selected_ids('camp');selected_object_ids=selected_ids('project')
    if selected_position_ids:rows=rows.filter(position_id__in=selected_position_ids)
    if selected_camp_ids:rows=rows.filter(camp_id__in=selected_camp_ids)
    if selected_object_ids:rows=rows.filter(construction_object_id__in=selected_object_ids)
    page=Paginator(rows,50).get_page(request.GET.get('page'))
    duplicate_map=service.duplicate_candidate_map(request.user.company)
    for row in page.object_list:row.duplicate_candidates=duplicate_map.get(row.pk,[])
    params=request.GET.copy();params.pop('page',None)
    object_rows=list(ConstructionObject.objects.filter(company=request.user.company).select_related('project').order_by('project__name','name','pk'))
    object_options=[{'pk':row.pk,'label':f'{row.project.name} → {row.name}'} for row in object_rows]
    return render(request,'personnel/recruitment_pool.html',{**context(request.user),'rows':page.object_list,'page':page,
        'pagination_query':params.urlencode(),'query':query,'stage':stage,
        'stage_choices':TalentPoolCandidate._meta.get_field('stage').choices,
        'position_options':Position.objects.filter(company=request.user.company).order_by('name','pk'),
        'camp_options':Camp.objects.filter(company=request.user.company).order_by('name','pk'),'object_options':object_options,
        'selected_position_ids':selected_position_ids,'selected_camp_ids':selected_camp_ids,'selected_object_ids':selected_object_ids})


@login_required
@require_GET
def candidate_card(request,pk):
    require_roles(request.user,service.READ)
    applications=RecruitmentCandidate.objects.select_related(
        'request__construction_object','request__assigned_to','arrival__movement_request','arrival__actual_stay').prefetch_related('documents').order_by('-created_at','-pk')
    row=get_object_or_404(TalentPoolCandidate.objects.filter(company=request.user.company).select_related(
        'position','construction_object','camp','base_city','responsible_hr','employed_employee','pass_ready_by').prefetch_related(
        'documents',Prefetch('vacancy_candidates',queryset=applications)),pk=pk)
    from .models import RecruitmentEvent
    events=RecruitmentEvent.objects.filter(company=request.user.company,candidate__pool_candidate=row).select_related(
        'request__construction_object','candidate','actor').order_by('-created_at','-pk')[:200]
    source_events=(row.source_data or {}).get('funnel_sources',[])
    source_applications=[event for event in source_events if event.get('sheet')=='План найма']
    stage_events=row.stage_events.select_related('actor')[:200]
    employment_candidates=review_employees(row)
    documents=list(row.documents.all())
    return render(request,'personnel/recruitment_candidate_card.html',{**context(request.user),'row':row,'events':events,
        'source_events':source_events,'source_applications':source_applications,'stage_events':stage_events,
        'recruitment_cycles':(row.source_data or {}).get('recruitment_cycles',[]),
        'base_documents':[doc for doc in documents if doc.kind=='BASE'],
        'manager_documents':[doc for doc in documents if doc.kind=='MANAGER'],
        'security_documents':[doc for doc in documents if doc.kind=='SECURITY'],
        'has_applications':bool(row.vacancy_candidates.all()),'employment_candidates':employment_candidates,
        'employment_review':(row.source_data or {}).get(REVIEW_KEY),'employment_return_to':'card',
        'employment_is_confirmed':employment_confirmed(row.employed_employee),
        'employment_can_link':role_code(request.user) in service.RECRUIT,
        'stage_sla':stage_status(row),'approval_flow':RECRUITMENT_APPROVAL_FLOW})


@login_required
@require_http_methods(['GET','POST'])
@transaction.atomic
def candidate_inline(request,pk):
    require_roles(request.user,service.READ)
    rows=(TalentPoolCandidate.objects.select_for_update() if request.method=='POST'
          else TalentPoolCandidate.objects.select_related('employed_employee'))
    row=get_object_or_404(rows,company=request.user.company,pk=pk)
    inline_source=request.GET.get('source','')
    can_edit=role_code(request.user) in service.RECRUIT
    if request.method=='POST':require_roles(request.user,service.RECRUIT)
    previous_stage=row.stage
    form=TalentPoolForm(request.POST if request.method=='POST' else None,request.FILES if request.method=='POST' else None,
        company=request.user.company,user=request.user,
        instance=row,auto_id=f'id_candidate_{row.pk}_%s')
    saved=False
    if request.method=='POST' and form.is_valid():
        with transaction.atomic():
            row=form.save()
            if previous_stage!=row.stage:
                TalentPoolStageEvent.objects.create(company=request.user.company,candidate=row,from_stage=previous_stage,
                    to_stage=row.stage,actor=request.user,note=form.cleaned_data.get('stage_reason','').strip())
            service.save_pool_documents(request.user,row,{
                'BASE':form.cleaned_data.get('base_documents',[]),'MANAGER':form.cleaned_data.get('manager_documents',[]),
                'SECURITY':form.cleaned_data.get('security_documents',[])})
        saved=True;form=TalentPoolForm(company=request.user.company,user=request.user,instance=row,
            auto_id=f'id_candidate_{row.pk}_%s')
    if not can_edit:
        for field in form.fields.values():field.disabled=True
    status=422 if request.method=='POST' and not saved else 200
    documents=list(row.documents.all())
    return render(request,'personnel/_recruitment_candidate_inline.html',{
        'row':row,'form':form,'can_edit':can_edit,
        'base_documents':[doc for doc in documents if doc.kind=='BASE'],
        'manager_documents':[doc for doc in documents if doc.kind=='MANAGER'],
        'security_documents':[doc for doc in documents if doc.kind=='SECURITY'],
        'can_administer_pool':role_code(request.user)=='ADMIN' and inline_source!='ready',
        'inline_source':inline_source,'saved':saved,'employment_candidates':review_employees(row),
        'employment_review':(row.source_data or {}).get(REVIEW_KEY),'employment_return_to':'list',
        'employment_is_confirmed':employment_confirmed(row.employed_employee),
        'employment_can_link':can_edit,'stage_sla':stage_status(row)},status=status)


@login_required
@require_POST
def candidate_employment_link(request,pk):
    require_roles(request.user,service.RECRUIT)
    employee_id=request.POST.get('employee')
    if not employee_id or not employee_id.isdigit():
        messages.error(request,'Выберите сотрудника ЗУП для связи.');return redirect('personnel:recruitment_list')
    try:
        with transaction.atomic():
            row=get_object_or_404(TalentPoolCandidate.objects.select_for_update(),company=request.user.company,pk=pk)
            employee=get_object_or_404(Employee.objects.select_for_update(),company=request.user.company,pk=int(employee_id),is_active=True)
            if employee.pk not in review_employee_ids(row):raise ValidationError('Выбранный сотрудник не входит в варианты проверки.')
            link_candidate(row,employee,request.user,'ручная проверка соответствия')
            remove_employee_from_other_reviews(request.user.company,employee.pk,row.pk)
    except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
    except ValueError as exc:messages.error(request,str(exc))
    except IntegrityError:messages.error(request,'Связь уже была изменена другим пользователем. Обновите страницу.')
    else:messages.success(request,f'{row.full_name} связан с сотрудником ЗУП {employee.display_name}.')
    if request.POST.get('return_to')=='card':return redirect('personnel:recruitment_candidate_card',pk=pk)
    return redirect(f"{reverse('personnel:recruitment_list')}?candidate_stage=employed")


@login_required
@require_POST
def candidate_restart(request,pk):
    require_roles(request.user,service.RECRUIT)
    try:row=service.restart_dismissed_candidate(request.user,pk)
    except TalentPoolCandidate.DoesNotExist:raise Http404
    except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
    else:
        messages.success(request,f'{row.full_name}: начат новый цикл повторного приёма. Предыдущая история сохранена.')
        return redirect('personnel:recruitment_candidate_card',pk=row.pk)
    if request.POST.get('return_to')=='card':return redirect('personnel:recruitment_candidate_card',pk=pk)
    return redirect('personnel:recruitment_list')


@login_required
@require_POST
def candidate_stage_update(request,pk):
    require_roles(request.user,service.RECRUIT)
    choices=dict(TalentPoolCandidate._meta.get_field('stage').choices)
    stage=request.POST.get('stage','')
    if stage not in choices:return JsonResponse({'error':'Выберите этап воронки.'},status=400)
    note=request.POST.get('note','').strip()
    with transaction.atomic():
        row=get_object_or_404(TalentPoolCandidate.objects.select_for_update(),company=request.user.company,pk=pk)
        previous=row.stage
        if previous!=stage:
            row.stage=stage;row.is_active=stage not in POOL_UNAVAILABLE_STAGES
            row.save(update_fields=['stage','is_active','updated_at'])
            TalentPoolStageEvent.objects.create(company=request.user.company,candidate=row,from_stage=previous,
                to_stage=stage,actor=request.user,note=note)
    return JsonResponse({'id':row.pk,'stage':row.stage,'stage_label':row.get_stage_display()})


@login_required
@require_POST
def candidate_stage_advance(request,pk):
    require_roles(request.user,service.RECRUIT)
    ajax=request.headers.get('X-Requested-With')=='XMLHttpRequest'
    try:
        row=advance_approval_stage(pk,request.user.company,request.user,request.POST.get('note',''))
    except TalentPoolCandidate.DoesNotExist:raise Http404
    except ValidationError as exc:
        if ajax:return JsonResponse({'error':'; '.join(exc.messages)},status=422)
        messages.error(request,'; '.join(exc.messages))
    else:
        if ajax:return JsonResponse({'id':row.pk,'stage':row.stage,'stage_label':row.get_stage_display()})
        messages.success(request,f'{row.full_name}: установлен этап «{row.get_stage_display()}».')
    if request.POST.get('return_to')=='card':return redirect('personnel:recruitment_candidate_card',pk=pk)
    return redirect('personnel:recruitment_list')


@login_required
@require_POST
def candidate_stage_return(request,pk):
    require_roles(request.user,service.RECRUIT)
    ajax=request.headers.get('X-Requested-With')=='XMLHttpRequest'
    try:
        row=return_approval_stage(pk,request.user.company,request.user,
            request.POST.get('stage',''),request.POST.get('reason',''))
    except TalentPoolCandidate.DoesNotExist:raise Http404
    except ValidationError as exc:
        if ajax:return JsonResponse({'error':'; '.join(exc.messages)},status=422)
        messages.error(request,'; '.join(exc.messages))
    else:
        if ajax:return JsonResponse({'id':row.pk,'stage':row.stage,'stage_label':row.get_stage_display()})
        messages.success(request,f'{row.full_name}: карточка возвращена на этап «{row.get_stage_display()}».')
    if request.POST.get('return_to')=='card':return redirect('personnel:recruitment_candidate_card',pk=pk)
    return redirect('personnel:recruitment_list')


@login_required
@require_http_methods(['GET','POST'])
@transaction.atomic
def pool_edit(request,pk=None):
    require_roles(request.user,service.RECRUIT)
    rows=TalentPoolCandidate.objects.select_for_update() if request.method=='POST' else TalentPoolCandidate.objects.all()
    row=get_object_or_404(rows,company=request.user.company,pk=pk) if pk else None
    previous_stage=row.stage if row else None
    create_anyway=row is None and request.POST.get('duplicate_action')=='create_anyway'
    form=TalentPoolForm(request.POST if request.method=='POST' else None,request.FILES if request.method=='POST' else None,
        company=request.user.company,user=request.user,instance=row,allow_duplicate=create_anyway)
    if request.method=='POST' and form.is_valid():
        activate_reserve=previous_stage=='RESERVE' and request.POST.get('reserve_action')=='work'
        with transaction.atomic():
            saved=form.save()
            if previous_stage and previous_stage!=saved.stage:
                TalentPoolStageEvent.objects.create(company=request.user.company,candidate=saved,from_stage=previous_stage,
                    to_stage=saved.stage,actor=request.user,note=form.cleaned_data.get('stage_reason','').strip())
            service.save_pool_documents(request.user,saved,{
                'BASE':form.cleaned_data.get('base_documents',[]),'MANAGER':form.cleaned_data.get('manager_documents',[]),
                'SECURITY':form.cleaned_data.get('security_documents',[])})
            if activate_reserve:
                source=dict(saved.source_data or {});source['funnel_stage']='NEW'
                saved.stage='NEW';saved.stage_started_at=timezone.now();saved.is_active=True;saved.source_data=source
                saved.save(update_fields=['stage','stage_started_at','is_active','source_data','updated_at'])
                TalentPoolStageEvent.objects.create(company=request.user.company,candidate=saved,from_stage='RESERVE',
                    to_stage='NEW',actor=request.user,note='Переведён из кадрового резерва в работу.')
        if activate_reserve:
            messages.success(request,f'{saved.full_name} переведён из резерва в работу.')
            return redirect('personnel:recruitment_pool_edit',pk=saved.pk)
        messages.success(request,'Кандидат сохранён в общем пуле.');return redirect('personnel:recruitment_pool')
    documents=list(row.documents.all()) if row else []
    return render(request,'personnel/recruitment_form.html',{**context(request.user),'title':'Карточка кандидата общего пула','form':form,
        'pool_form':True,'editing_pool_candidate':row,'duplicate_candidates':form.duplicate_candidates,
        'base_documents':[doc for doc in documents if doc.kind=='BASE'],
        'manager_documents':[doc for doc in documents if doc.kind=='MANAGER'],
        'security_documents':[doc for doc in documents if doc.kind=='SECURITY']})


@login_required
@require_http_methods(['GET','POST'])
def reserve_create(request):
    """Create a candidate card directly on the reserve stage."""
    require_roles(request.user,service.RECRUIT)
    form=ReserveCandidateForm(request.POST if request.method=='POST' else None,
        company=request.user.company,user=request.user)
    duplicates=[]
    if request.method=='POST' and form.is_valid():
        data=form.cleaned_data
        duplicates=service.duplicate_candidates(request.user.company,data['full_name'],data['phone'])
        create_anyway=request.POST.get('duplicate_action')=='create_anyway'
        if duplicates and not create_anyway:
            form.add_error(None,'Такой кандидат уже есть. Откройте существующую карточку или подтвердите создание новой.')
        else:
            position_name=data['position_name'];matches=list(Position.objects.filter(
                company=request.user.company,name__iexact=position_name)[:2]) if position_name else []
            position=matches[0] if len(matches)==1 else None
            started_on=data['started_on'] or timezone.localdate();responsible=data['responsible_hr']
            source={'origin':'manual_reserve','source_sheet':'Ручной резерв','funnel_stage':'RESERVE',
                'full_name':data['full_name'],'phone':data['phone'],'position':position_name,
                'notes':data['notes'],'responsible_hr':responsible.name if responsible else '',
                'reserve_started_on':started_on.isoformat()}
            source['funnel_sources']=[{'sheet':'Ручной резерв','row':0,'stage':'RESERVE','stage_label':'Резерв',
                'event_date':started_on.isoformat(),'position':position_name,'construction_site':'','phone':data['phone'],
                'details':data['notes'],'data':dict(source)}]
            with transaction.atomic():
                row=TalentPoolCandidate.objects.create(company=request.user.company,full_name=data['full_name'],phone=data['phone'],
                    notes=data['notes'],position=position,responsible_hr=responsible,stage='RESERVE',is_active=True,
                    source_data=source,created_by=request.user)
                TalentPoolStageEvent.objects.create(company=request.user.company,candidate=row,from_stage='RESERVE',
                    to_stage='RESERVE',actor=request.user,note='Создана быстрая запись в кадровом резерве.')
            messages.success(request,f'{row.full_name} добавлен в резерв.')
            return redirect('personnel:recruitment_candidate_card',pk=row.pk)
    return render(request,'personnel/recruitment_reserve_form.html',{**context(request.user),'form':form,'duplicates':duplicates})


@login_required
@require_POST
def candidate_merge(request,pk):
    require_roles(request.user,service.RECRUIT)
    target=request.POST.get('target','')
    if not target.isdigit():messages.error(request,'Выберите основную карточку.')
    else:
        try:saved=service.merge_pool_candidates(request.user,pk,int(target))
        except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
        except IntegrityError:messages.error(request,'Не удалось объединить карточки из-за связанных данных.')
        else:messages.success(request,f'Дубль объединён. Основная карточка: {saved.full_name} №{saved.pk}.')
    return redirect('personnel:recruitment_list' if request.POST.get('return_to')=='bank' else 'personnel:recruitment_pool')


@login_required
@require_POST
def candidate_delete(request,pk):
    require_roles(request.user,service.RECRUIT)
    with transaction.atomic():
        row=get_object_or_404(TalentPoolCandidate.objects.select_for_update(),company=request.user.company,pk=pk)
        full_name=row.full_name
        blockers=service.pool_candidate_delete_blockers(row)
        if blockers:
            messages.warning(request,f'Карточка «{full_name}» не удалена: '+', '.join(blockers)+'. Используйте архив или объедините дубли.')
        else:
            row.delete();messages.success(request,f'Кандидат «{full_name}» удалён.')
    if blockers and request.POST.get('return_to')=='card':
        return redirect('personnel:recruitment_candidate_card',pk=pk)
    return redirect('personnel:recruitment_list')


@login_required
@require_http_methods(['GET','POST'])
def pool_import(request):
    require_roles(request.user,service.RECRUIT)
    form=TalentPoolImportForm(request.POST if request.method=='POST' else None,request.FILES if request.method=='POST' else None)
    if request.method=='POST' and form.is_valid():
        from .talent_pool_import import import_sheet
        try:result=import_sheet(request.user,form.cleaned_data['file'])
        except ValidationError as exc:error(form,exc)
        else:
            messages.success(request,f"Воронка загружена: создано карточек {result['created']}, обновлено {result['updated']}, без изменений {result['skipped']}.")
            return redirect('personnel:recruitment_pool')
    return render(request,'personnel/recruitment_form.html',{**context(request.user),'title':'Импорт воронки подбора','form':form})


@login_required
@require_http_methods(['GET','POST'])
def request_edit(request,pk=None):
    require_roles(request.user,service.REQUESTERS)
    row=get_object_or_404(RecruitmentRequest,company=request.user.company,pk=pk) if pk else None
    initial={key:request.GET[key] for key in ('construction_object','camp') if key in request.GET}
    if request.GET.get('position'):
        from apps.resources.models import Position
        matches=list(Position.objects.filter(company=request.user.company,name__iexact=request.GET['position'].strip())[:2])
        if len(matches)==1:initial['position_ref']=matches[0].pk
    form=RequestForm(request.POST if request.method=='POST' else None,company=request.user.company,user=request.user,instance=row,initial=initial)
    if request.method=='POST' and form.is_valid():
        selections=({code:request.POST.getlist('approval_'+code) for code in ('PROJECT','LABOR')}
            if any(key.startswith('approval_') for key in request.POST) else None)
        try:saved=service.save_request(request.user,form.cleaned_data,pk,form.cleaned_data['revision'],selections)
        except (ValidationError,IntegrityError) as exc:error(form,exc)
        else:
            messages.success(request,'Заявка сохранена.');return redirect('personnel:recruitment_detail',pk=saved.pk)
    objects=list(ConstructionObject.objects.filter(company=request.user.company).values_list('pk','parent_id'))
    parents=dict(objects);request_camps={str(object_id):set() for object_id,_ in objects}
    from .models import CampObjectLink
    for object_id,camp_id in CampObjectLink.objects.filter(company=request.user.company,camp__is_active=True).values_list('construction_object_id','camp_id'):
        current=object_id;seen=set()
        while current and current not in seen:
            seen.add(current);request_camps.setdefault(str(current),set()).add(camp_id);current=parents.get(current)
    from apps.accounts.approval_routes import ensure_template
    from apps.accounts.approval_assignments import assignments
    route_template=ensure_template(request.user.company,'RECRUITMENT',request.user)
    route_fields=[]
    scope_object = (form.cleaned_data.get('construction_object') if form.is_bound and form.is_valid()
        else row.construction_object if row else None)
    scope_camp = (form.cleaned_data.get('camp') if form.is_bound and form.is_valid()
        else row.camp if row else None)
    for stage in route_template.stages.filter(is_active=True):
        pool_rows=assignments(request.user.company,'RECRUITMENT',stage.code,
            construction_object=scope_object,camp=scope_camp)
        pool=[assignment.user for assignment in pool_rows]
        selected_ids=set(request.POST.getlist('approval_'+stage.code)) if request.method=='POST' else {
            str(assignment.user_id) for assignment in pool_rows
            if assignment.is_default or len(pool)==1}
        route_fields.append({'stage':stage,'choices':[{'user':person,'selected':str(person.pk) in selected_ids} for person in pool]})
    return render(request,'personnel/recruitment_form.html',{**context(request.user),'title':'Изменить заявку' if pk else 'Новая заявка на подбор','form':form,'row':row,'request_form':True,
        'request_camps':{key:sorted(value) for key,value in request_camps.items()},'approval_route_fields':route_fields})


@login_required
@require_http_methods(['GET','POST'])
def request_detail(request,pk):
    require_roles(request.user,service.READ)
    row=get_object_or_404(requests_for(request.user),pk=pk)
    from . import recruitment_request_workflow as approval
    assignment_form=RecruiterAssignmentForm(initial={'revision':row.revision},company=request.user.company,current=row.assigned_to)
    close_form=ClosureReasonForm(initial={'revision':row.revision})
    if request.method=='POST':
        action=request.POST.get('action')
        if action in {'approval_approve','approval_reject'}:
            try:approval.decide(request.user,row,action=='approval_approve',request.POST.get('comment',''))
            except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
            else:messages.success(request,'Заявка согласована и передана дальше.' if action=='approval_approve' else 'Заявка возвращена автору на доработку.')
            return redirect('personnel:recruitment_detail',pk=pk)
        if action=='assign':
            require_roles(request.user,service.ASSIGN)
            bound=RecruiterAssignmentForm(request.POST,company=request.user.company,current=row.assigned_to)
        elif action=='close':
            require_roles(request.user,service.REQUESTERS|service.RECRUIT)
            bound=ClosureReasonForm(request.POST)
        else:
            raise PermissionDenied('Неизвестное действие.')
        if bound.is_valid():
            try:
                if action=='assign':service.assign_request(request.user,pk,bound.cleaned_data['recruiter'],bound.cleaned_data['revision'])
                else:service.close_request(request.user,pk,bound.cleaned_data['revision'],bound.cleaned_data['reason'])
            except (ValidationError,IntegrityError) as exc:error(bound,exc)
            else:return redirect('personnel:recruitment_detail',pk=pk)
        if action=='assign':assignment_form=bound
        else:close_form=bound
    role=role_code(request.user)
    approved=row.approval_status=='APPROVED'
    can_manage=approved and not row.completed_at and not row.cancelled_at and (not row.closed_at or row.close_kind=='AUTO') and (
        role in {'ADMIN','HR_HEAD','RECRUITMENT_HEAD','PEREVAKHTA_SPECIALIST'} or role=='RECRUITER' and row.assigned_to_id==request.user.pk)
    from apps.accounts.approval_routes import route_block
    return render(request,'personnel/recruitment_detail.html',{**context(request.user),'can_dispatch':role in service.DISPATCH and not row.completed_at,
        'row':row,'progress':service.progress(row),'assignment_form':assignment_form,'close_form':close_form,
        'approval_steps':approval.route_summary(row),'approval_task':approval.active_task(row),
        'can_approve_request':approval.can_decide(request.user,row),
        'can_edit_request':role in service.REQUESTERS and row.approval_status not in {'PROJECT_APPROVAL','LABOR_APPROVAL'} and not row.completed_at and not row.cancelled_at and not row.closed_at,
        'can_close_request':approved and role in service.REQUESTERS|service.RECRUIT and not row.completed_at and not row.cancelled_at and not row.closed_at,
        'can_assign_recruiter':approved and role in service.ASSIGN and not row.completed_at and not row.cancelled_at and not row.closed_at,
        'can_manage_candidates':can_manage,'can_add_candidates':can_manage and not row.closed_at,
        'events':row.events.select_related('actor','candidate')[:100],
        'unified_approval':route_block(row,'RECRUITMENT',request.user)})


@login_required
@require_http_methods(['GET','POST'])
def candidate_edit(request,request_pk,pk=None):
    require_roles(request.user,service.RECRUIT)
    row=get_object_or_404(RecruitmentRequest,company=request.user.company,pk=request_pk)
    if row.closed_at and (pk is None or row.close_kind=='FORCED'):raise PermissionDenied('Подбор по заявке закрыт.')
    try:service.owned(request.user,row)
    except ValidationError as exc:raise PermissionDenied('; '.join(exc.messages))
    c=get_object_or_404(RecruitmentCandidate,company=request.user.company,request=row,pk=pk) if pk else None
    form=CandidateForm(request.POST if request.method=='POST' else None,request.FILES if request.method=='POST' else None,company=request.user.company,request_row=row,instance=c)
    if request.method=='POST' and form.is_valid():
        try:service.save_candidate(request.user,row.pk,form.cleaned_data,pk,form.cleaned_data['revision'],files=form.cleaned_data['documents'])
        except (ValidationError,IntegrityError) as exc:error(form,exc)
        else:
            messages.success(request,'Кандидат сохранён.');return redirect('personnel:recruitment_detail',pk=row.pk)
    return render(request,'personnel/recruitment_form.html',{**context(request.user),'title':'Изменить кандидата' if pk else 'Новый кандидат','form':form,'row':row})


@login_required
@require_POST
def candidate_handoff(request,pk):
    require_roles(request.user,service.RECRUIT|service.DISPATCH)
    c=get_object_or_404(RecruitmentCandidate,company=request.user.company,pk=pk)
    form=RevisionForm(request.POST)
    if form.is_valid():
        try:prep=service.handoff(request.user,pk,form.cleaned_data['revision'])
        except (ValidationError,IntegrityError) as exc:messages.error(request,'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Данные изменились. Обновите страницу.')
        else:
            messages.success(request,'Создана подготовка заезда. Заполните местонахождение и плановую дату, затем отправьте заявку на согласование.')
            if role_code(request.user) in service.DISPATCH:return redirect('personnel:recruitment_arrival',pk=prep.pk)
    else:messages.error(request,'Форма передачи устарела. Обновите страницу.')
    return redirect('personnel:recruitment_detail',pk=c.request_id)


@login_required
@require_POST
def bulk_arrival_handoff(request):
    require_roles(request.user,service.DISPATCH)
    try:
        batch,preparations=service.bulk_prepare_arrivals(request.user,request.POST.getlist('selected'))
    except (ValidationError,IntegrityError) as exc:
        messages.error(request,'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Данные изменились. Обновите страницу.')
        return redirect('personnel:new_employee_arrivals')
    messages.success(request,f'Создан черновик пакетной заявки: {len(preparations)} сотрудников. Заполните обязательные данные.')
    return redirect('personnel:recruitment_arrival_bulk_edit',batch=batch)


@login_required
@require_POST
def ready_arrival_handoff(request):
    require_roles(request.user,service.ARRIVAL_PROCESSORS)
    try:
        batch,requests=service.bulk_prepare_pool_arrivals(request.user,request.POST.getlist('selected'))
    except (ValidationError,IntegrityError) as exc:
        messages.error(request,'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Данные изменились. Обновите страницу.')
        return redirect('personnel:recruitment_ready')
    messages.success(request,f'Создан черновик заявки на заезд: {len(requests)} сотрудников. Заполните обязательные данные.')
    return redirect(f'{reverse("personnel:recruitment_arrival_bulk_edit",args=[batch])}?back=ready')


@login_required
@require_POST
def pool_bulk_action(request):
    if role_code(request.user)!='ADMIN':raise PermissionDenied('Архивом и удалением карточек управляет только администратор.')
    try:ids=sorted({int(value) for value in request.POST.getlist('selected')})
    except (TypeError,ValueError):ids=[]
    action=request.POST.get('action','')
    if not ids:messages.error(request,'Выберите хотя бы одного сотрудника.')
    elif action not in {'archive','restore','delete'}:messages.error(request,'Неизвестное действие с карточками.')
    else:
        with transaction.atomic():
            rows=list(TalentPoolCandidate.objects.select_for_update().filter(company=request.user.company,pk__in=ids))
            if len(rows)!=len(ids):raise PermissionDenied('Одна из выбранных карточек недоступна.')
            if action=='archive':
                now=timezone.now()
                TalentPoolCandidate.objects.filter(company=request.user.company,pk__in=ids).update(
                    archived_at=now,archived_by=request.user,is_active=False)
                from apps.planning.models import WorkTask
                from apps.planning.task_services import state
                for task in WorkTask.objects.filter(company=request.user.company,kind='PASS',pass_candidate_id__in=ids,status='OPEN'):
                    state(task,'SUPERSEDED',request.user,'Карточка перенесена в архив.')
                messages.success(request,f'В архив перенесено карточек: {len(rows)}.')
            elif action=='restore':
                for row in rows:
                    row.archived_at=None;row.archived_by=None;row.is_active=row.stage not in POOL_UNAVAILABLE_STAGES
                    row.save(update_fields=['archived_at','archived_by','is_active','updated_at'])
                messages.success(request,f'Из архива восстановлено карточек: {len(rows)}.')
            else:
                deleted=blocked=0
                for row in rows:
                    if row.vacancy_candidates.exists() or row.movement_requests.exists():blocked+=1;continue
                    row.delete();deleted+=1
                if deleted:messages.success(request,f'Удалено карточек: {deleted}.')
                if blocked:messages.warning(request,f'Не удалено связанных карточек: {blocked}. Перенесите их в архив.')
    return_state=request.POST.get('return_state','')
    target=reverse('personnel:recruitment_list')
    if return_state in {'archived','all'}:target+=f'?pool_state={return_state}'
    return redirect(target)


@login_required
@require_http_methods(['GET','POST'])
def bulk_arrival_edit(request,batch):
    require_roles(request.user,service.ARRIVAL_PROCESSORS)
    rows=list(MovementReviewRequest.objects.filter(company=request.user.company,requested_by=request.user,
        approval_batch=batch,kind='ARRIVAL').select_related('person','construction_object','to_camp').order_by('person__full_name','pk'))
    if not rows:raise Http404('Черновик пакетной заявки не найден.')
    submitted=any(row.status!='OPEN' for row in rows)
    return_to=request.GET.get('back') or request.POST.get('back')
    return_to='ready' if return_to=='ready' else ''
    action=request.POST.get('action') if request.method=='POST' else ''
    if request.method=='POST' and action=='cancel' and not submitted:
        try:service.cancel_bulk_arrival_draft(request.user,batch,request.POST.get('reason',''))
        except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
        else:
            messages.success(request,'Пакетный черновик отменён. Сотрудники возвращены в рекомендации.')
            return redirect('personnel:recruitment_ready' if return_to=='ready' else 'personnel:new_employee_arrivals')
    confirm=action=='submit'
    initial_object=rows[0].construction_object_id if len({row.construction_object_id for row in rows})==1 else None
    initial_camp=rows[0].to_camp_id if len({row.to_camp_id for row in rows})==1 else None
    common=BulkArrivalCommonForm(request.POST if request.method=='POST' else None,company=request.user.company,required=confirm,
        initial={'construction_object':initial_object,'camp':initial_camp})
    row_forms=[]
    for row in rows:
        initial={'planning_position_name':row.planning_position_name,'position_name':row.position_name,'base_city':row.base_city,
            'phone':row.phone,'movement_date':row.movement_date,'planned_hub_departure_date':row.planned_hub_departure_date,'note':row.note}
        form=BulkArrivalRowForm(request.POST if request.method=='POST' else None,prefix=f'row-{row.pk}',required=confirm,initial=initial)
        if submitted:
            for field in form.fields.values():field.disabled=True
        row_forms.append((row,form))
    if submitted:
        for field in common.fields.values():field.disabled=True
    if request.method=='POST' and action!='cancel' and not submitted:
        valid=common.is_valid() and all(form.is_valid() for _,form in row_forms)
        if valid:
            try:service.save_bulk_arrival_draft(request.user,batch,common.cleaned_data['construction_object'],common.cleaned_data['camp'],
                {row.pk:form.cleaned_data for row,form in row_forms},submit=confirm)
            except (ValidationError,IntegrityError) as exc:messages.error(request,'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Данные изменились. Обновите страницу.')
            else:
                messages.success(request,'Пакетная заявка отправлена на согласование.' if confirm else 'Черновик сохранён.')
                if confirm:return redirect('personnel:my_movement_requests')
                return redirect('personnel:recruitment_arrival_bulk_edit',batch=batch)
    from apps.projects.models import ConstructionObject
    from .models import CampObjectLink
    objects=list(ConstructionObject.objects.filter(company=request.user.company).values_list('pk','parent_id'))
    parents=dict(objects);project_camps={str(pk):set() for pk,_ in objects}
    for object_id,camp_id in CampObjectLink.objects.filter(company=request.user.company,camp__is_active=True).values_list('construction_object_id','camp_id'):
        current=object_id;seen=set()
        while current and current not in seen:
            seen.add(current);project_camps.setdefault(str(current),set()).add(camp_id);current=parents.get(current)
    from apps.planning.models import WorkTask
    approval_task=WorkTask.objects.filter(company=request.user.company,key=f'personnel-movement-batch:{batch}').first()
    return render(request,'personnel/recruitment_arrival_bulk.html',{**context(request.user),'personnel_section':'movements',
        'batch':batch,'rows':rows,'common_form':common,'row_forms':row_forms,'submitted':submitted,
        'project_camps':{key:sorted(value) for key,value in project_camps.items()},'approval_task':approval_task,
        'return_to':return_to})


@login_required
@require_GET
def document_download(request,pk):
    require_roles(request.user,service.READ)
    doc=get_object_or_404(CandidateDocument,company=request.user.company,candidate__company=request.user.company,pk=pk)
    return document_response(doc)


def document_response(doc):
    try:stream=doc.file.open('rb')
    except FileNotFoundError:raise Http404('Файл не найден в хранилище.')
    response=FileResponse(stream,as_attachment=True,filename=doc.original_name,content_type='application/octet-stream')
    response['X-Content-Type-Options']='nosniff';response['Cache-Control']='private, no-store'
    return response


@login_required
@require_GET
def pool_document_download(request,pk):
    require_roles(request.user,service.READ)
    doc=get_object_or_404(TalentPoolDocument,company=request.user.company,candidate__company=request.user.company,pk=pk)
    return document_response(doc)


@login_required
@require_http_methods(['GET','POST'])
def arrival_edit(request,pk):
    require_roles(request.user,service.DISPATCH)
    prep=get_object_or_404(ArrivalPreparation.objects.select_related('candidate__request__construction_object','actual_stay','employee','camp'),company=request.user.company,pk=pk)
    form=ArrivalForm(request.POST if request.method=='POST' and request.POST.get('action')!='cancel' else None,company=request.user.company,preparation=prep)
    cancel_form=ReasonForm(request.POST if request.method=='POST' and request.POST.get('action')=='cancel' else None,initial={'revision':prep.revision})
    if request.method=='POST':
        action=request.POST.get('action');bound=cancel_form if action=='cancel' else form
        if bound.is_valid():
            try:
                if action=='cancel':service.cancel_preparation(request.user,pk,bound.cleaned_data['revision'],bound.cleaned_data['reason'])
                elif action in {'save','confirm','submit'}:service.prepare_arrival(request.user,pk,bound.cleaned_data['revision'],bound.cleaned_data,confirm=action=='confirm',workflow=action=='submit')
                else:raise ValidationError('Неизвестное действие.')
            except (ValidationError,IntegrityError) as exc:error(bound,exc)
            else:
                messages.success(request,'Заезд отправлен руководителю на согласование.' if action=='submit' else 'Заезд подтверждён.' if action=='confirm' else 'Подготовка заезда сохранена.')
                if action=='submit':return redirect('personnel:my_movement_requests')
                if action=='confirm':return redirect('personnel:movements')
                return redirect('personnel:recruitment_arrival',pk=pk)
    return render(request,'personnel/recruitment_arrival.html',{**context(request.user),'personnel_section':'movements','prep':prep,'form':form,'cancel_form':cancel_form})
