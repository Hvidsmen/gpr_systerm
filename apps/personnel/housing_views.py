from calendar import monthrange
from datetime import date,datetime,timedelta
from io import BytesIO
import logging
from time import perf_counter
from urllib.parse import urlencode
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError,PermissionDenied
from core.fact_edit_window import can_edit_fact_day,require_fact_day,window_context
from django.db import transaction,IntegrityError
from django.db.models import Count,Q
from django.http import FileResponse,HttpResponse,Http404
from django.shortcuts import get_object_or_404,redirect,render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from core.permissions import role_code
from .views import access,scoped
from .models import Camp,CampObjectLink,CampStay,HousingEvent,MovementExcelSiteMapping,MovementReviewRequest,Person,Board,StaffingGroup,StaffingSlot
from .forms import CampForm,MovementForm,MovementExcelSiteBulkMappingForm,MovementExcelSiteMappingForm,MovementRecommendationForm,MovementReviewForm,NewEmployeeRegistrationForm,PersonScheduleForm,ZupScheduleChangeForm
from . import housing
from .services import calendar_for,departure_days

PERFORMANCE=logging.getLogger('gpr.performance')


def selected_day(request):
    try:return forms.DateField().clean((request.POST if request.method=='POST' else request.GET).get('date') or timezone.localdate().isoformat())
    except ValidationError:return timezone.localdate()


def camp_url(camp):return reverse('personnel:housing')+f'?camp={camp.pk}'


def movement_access(request):
    from core.permissions import require_roles
    require_roles(request.user,{'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'})


def departure_base_city(request,employee):
    """Resolve one employee's departure city without accepting foreign rows."""
    from .models import BaseCity
    from . import base_cities
    choice=request.POST.get(f'base_city_{employee.pk}','')
    if choice=='__new__':
        name=base_cities.normalize_name(request.POST.get(f'new_base_city_{employee.pk}',''))
        if not name:raise ValidationError(f'{employee.display_name}: укажите новый базовый город.')
        if base_cities.find(request.user.company,name,active=False):
            raise ValidationError(f'{employee.display_name}: такой город находится в архиве. Восстановите его в справочнике или выберите другой.')
        return name
    try:city_id=int(choice)
    except (TypeError,ValueError):raise ValidationError(f'{employee.display_name}: выберите базовый город.')
    city=BaseCity.objects.filter(company=request.user.company,pk=city_id,is_active=True,merged_into__isnull=True).first()
    if city is None:raise ValidationError(f'{employee.display_name}: выбранный базовый город недоступен.')
    return city.name


@login_required
@require_http_methods(['GET','POST'])
def remove_from_dispatch(request,pk):
    movement_access(request)
    person=get_object_or_404(Person.objects.select_related('employee'),pk=pk,company=request.user.company,dispatcher_removed_at=None)
    active=person.assignments.filter(planning_position__isnull=False,cancelled_at=None,replaced_on=None).exists()
    pending=person.movement_review_requests.filter(status='OPEN').exists()
    if request.method=='POST':
        reason=' '.join(request.POST.get('reason','').split())
        if active:messages.error(request,'Сначала удалите действующую привязку сотрудника.')
        elif pending:messages.error(request,'Сначала завершите или отмените открытую заявку перевахты.')
        elif not reason:messages.error(request,'Укажите причину удаления из диспетчерской.')
        else:
            person.dispatcher_removed_at=timezone.now();person.dispatcher_removed_by=request.user;person.dispatcher_removal_reason=reason
            person.save(update_fields=['dispatcher_removed_at','dispatcher_removed_by','dispatcher_removal_reason','updated_at'])
            messages.success(request,f'{person.display_name} удалён из диспетчерской. Кадровая карточка и история сохранены.')
            return redirect(reverse('personnel:housing'))
    return render(request,'personnel/remove_from_dispatch.html',{'person':person,'has_active_assignment':active,'has_pending_request':pending,'personnel_section':'management'})


@login_required
def camps(request):
    from core.permissions import require_roles,READ_ROLES
    require_roles(request.user,READ_ROLES|{'HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST','MECHANIZATION_DISPATCHER','ALL_FACT_DISPATCHER'})
    qs=Camp.objects.filter(company=request.user.company).prefetch_related('objects_served')
    query=request.GET.get('q','').strip()
    if query:qs=qs.filter(Q(name__icontains=query)|Q(address__icontains=query)|Q(objects_served__name__icontains=query)).distinct()
    if request.GET.get('export')=='xlsx':
        return workbook_response('camps.xlsx','Местонахождение',[['Местонахождение','Расположение','Действующий','Связанные объекты'],*[[c.name,c.address,'Да' if c.is_active else 'Нет','; '.join(o.name for o in c.objects_served.all())] for c in qs]])
    return render(request,'personnel/camps.html',{'camps':qs,'query':query})


@login_required
@require_http_methods(['GET','POST'])
def camp_edit(request,pk=None):
    access(request)
    obj=get_object_or_404(scoped(request,Camp),pk=pk) if pk else Camp(company=request.user.company)
    form=CampForm(request.POST if request.method=='POST' else None,company=request.user.company,instance=obj)
    if request.method=='POST' and form.is_valid():
        try:
            with transaction.atomic():
                from apps.accounts.models import Company
                from django.db.models import F
                Company.objects.filter(pk=request.user.company_id).update(name=F('name'))
                # Match production's object-before-camp lock order, including FK checks.
                from apps.projects.models import ConstructionObject
                object_ids={row.pk for row in form.cleaned_data['objects_served']}
                if obj.pk:object_ids.update(obj.objects_served.values_list('pk',flat=True))
                list(ConstructionObject.objects.select_for_update().filter(company=request.user.company,pk__in=object_ids).order_by('pk'))
                if obj.pk:
                    current=Camp.objects.select_for_update().get(pk=obj.pk)
                    if current.updated_at.isoformat()!=form.cleaned_data['version']:raise ValidationError('Местонахождение или связи уже изменены другим пользователем. Обновите форму.')
                saved=form.save();selected={o.pk for o in form.cleaned_data['objects_served']}
                saved.object_links.exclude(construction_object_id__in=selected).delete()
                for object_id in selected:
                    CampObjectLink.objects.get_or_create(company=request.user.company,camp=saved,construction_object_id=object_id)
        except IntegrityError:form.add_error('name','Такое местонахождение уже существует. Обновите справочник.')
        except ValidationError as exc:form.add_error(None,'; '.join(exc.messages))
        else:
            messages.success(request,'Местонахождение и связи с объектами сохранены.');return redirect('personnel:camps')
    return render(request,'personnel/form.html',{'form':form,'title':'Изменить местонахождение' if pk else 'Новое местонахождение'})


def roster_rows(company,camp,day,query='',position=''):
    stays=housing.present_stays(company,day).filter(camp=camp).select_related('person__employee__position__planning_mapping__brigade__group','person__schedule_slot__pattern','person__schedule_slot__group__board','recorded_by')
    if query:stays=stays.filter(Q(person__full_name__icontains=query)|Q(person__employee_number__icontains=query)|Q(person__employee__employee_number__icontains=query)|Q(person__employee__zup_full_name__icontains=query)|Q(person__employee__position__name__icontains=query))
    if position:stays=stays.filter(person__employee__position_id=position)
    days=[day.replace(day=n) for n in range(1,monthrange(day.year,day.month)[1]+1)]
    rows=[]
    for stay in stays.order_by('person__employee__position__name','person__full_name','pk'):
        person=stay.person;slot=housing.schedule_slot(person);calendar=calendar_for(slot,person=person,start=day.replace(day=1),end=day+timedelta(days=730))
        planned_departure=next(iter(departure_days(calendar,stay.arrived_on)),'')
        departure_date=date.fromisoformat(planned_departure) if planned_departure else None
        until_departure=(departure_date-day).days if departure_date else None
        rows.append({'stay':stay,'person':person,'position':person.employee.position if person.employee_id else None,'slot':slot,
            'codes':[calendar.get(d.isoformat(),'') for d in days],'today_code':calendar.get(day.isoformat(),''),
            'planned_departure':planned_departure,'planned_departure_display':departure_date,'departure_days':until_departure,
            'departure_warning':('overdue' if until_departure<0 else 'soon' if until_departure<=14 else '') if until_departure is not None else '',
            'position_label':str(person.employee.position) if person.employee_id and person.employee.position_id else slot.group.position if slot else 'Должность не указана'})
    from apps.resources.group_order import position_order
    rows.sort(key=lambda row:(position_order(row['position'],row['position_label']),row['person'].full_name.casefold()))
    return rows,days


@login_required
@require_http_methods(['GET','POST'])
def workspace(request, movements=False, movement_page='new'):
    started=perf_counter();checkpoint=started;timings={}
    def mark(name):
        nonlocal checkpoint
        now=perf_counter();timings[name]=(now-checkpoint)*1000;checkpoint=now
    movements = movements or request.method == 'POST' or bool(request.GET.get('employee') or request.GET.get('person') or request.GET.get('action'))
    movement_access(request) if movements else access(request)
    day=selected_day(request) if movements else timezone.localdate()
    template = 'personnel/housing_movements.html' if movements else 'personnel/housing.html'
    extra = {**movement_context(request),'dispatcher_page':movement_page,'movement_page':movement_page} if movements else {'personnel_section':'management','personnel_today_only':True}
    prepared_recommendations=None
    if not movements:
        extra.update(recruitment_dispatch_data(request.user.company))
    from .rotation import RotationFilter,normalize_rotation_filter_data,rotation_project_camps,rotation_rows
    extra['rotation_project_camps']=rotation_project_camps(request.user.company)
    raw=request.GET.copy()
    if request.method=='POST':
        for name in ['construction_object','camps','camp','date','q','position','state']:
            if name in request.POST:raw.setlist(name,request.POST.getlist(name))
    raw['date']=str(day)
    raw=normalize_rotation_filter_data(raw,request.user.company)
    selector=RotationFilter(raw,company=request.user.company)
    if not selector.is_valid():
        if raw.get('camp'):raise Http404('Местонахождение не найдено.')
        return render(request,template,{**extra,'rotation_filter':selector,'day':day},status=400)
    selected_camps=selector.selected_camps(request.user.company)
    extra['rotation_filter']=selector
    scope_pairs=[('construction_object',selector.cleaned_data['construction_object'].pk),
        *[('camps',selected.pk) for selected in selected_camps]]
    if selector.cleaned_data.get('q'):scope_pairs.append(('q',selector.cleaned_data['q']))
    if selector.cleaned_data.get('position'):scope_pairs.append(('position',selector.cleaned_data['position'].pk))
    dispatcher_scope_query=urlencode(scope_pairs)
    extra['dispatcher_scope_query']=dispatcher_scope_query
    if movements:
        from .movement_recommendations import build as build_recommendations
        recommendation_rows=rotation_rows(request.user.company,list(selected_camps),timezone.localdate(),
            construction_object=selector.cleaned_data.get('construction_object'),query=selector.cleaned_data.get('q',''),
            position=selector.cleaned_data.get('position'),include_unassigned=True)[0]
        prepared_recommendations=filter_recommendations(
            build_recommendations(request.user.company,timezone.localdate(),camps=selected_camps,rows=recommendation_rows),
            selector.cleaned_data.get('q',''),selector.cleaned_data.get('position'))
        extra.update(arrival_recommendation_count=len(prepared_recommendations['ARRIVAL']),
            departure_recommendation_count=len(prepared_recommendations['DEPARTURE']))
    camps=(Camp.objects.filter(company=request.user.company) if movements else scoped(request,Camp)).order_by('name')
    camp_id=(request.POST if request.method=='POST' else request.GET).get('camp')
    camp=get_object_or_404(camps,pk=camp_id) if camp_id else selected_camps.first()
    if camp is None:return render(request,template,{**extra,'rotation_filter':selector,'camps':camps,'day':day,'no_camp_match':True})
    mark('filters')
    workflow_action=request.POST.get('workflow_action','move') if request.method=='POST' else ''
    direct_role=role_code(request.user) in {'ADMIN','PERSONNEL_DISPATCHER'}
    setup_direct=request.method=='POST' and workflow_action=='move' and direct_role and request.POST.get('direct_fact') in {'1','on','true'}
    if setup_direct:
        try:
            housing.require_movement_day(request.user,day)
        except ValidationError as exc:raise PermissionDenied('; '.join(exc.messages))
    kind=request.GET.get('action','ARRIVAL');kind=kind if kind in {'ARRIVAL','DEPARTURE','TRANSFER','DISMISSAL'} else 'ARRIVAL'
    selected_employee=request.GET.get('employee','')
    if not selected_employee.isdigit() and request.GET.get('person','').isdigit():
        selected_employee=str(Person.objects.filter(company=request.user.company,pk=request.GET['person']).values_list('employee_id',flat=True).first() or '')
    from django.core import signing
    from apps.resources.models import Employee
    personal_token=request.POST.get('personal_scope','') if request.method=='POST' else ''
    if personal_token:
        try:
            personal=signing.loads(personal_token,salt='personnel-single-movement',max_age=12*3600)
            if personal.get('user')!=request.user.pk or personal.get('company')!=request.user.company_id:raise signing.BadSignature
            selected_employee=str(personal['employee'])
        except (signing.BadSignature,KeyError,TypeError):raise Http404('Персональная форма перемещения устарела.')
    fixed_employee=int(selected_employee) if selected_employee.isdigit() else None
    if fixed_employee:
        get_object_or_404(Employee,company=request.user.company,pk=fixed_employee)
        personal_token=signing.dumps({'user':request.user.pk,'company':request.user.company_id,'employee':fixed_employee},salt='personnel-single-movement')
    recommendation_prefill=request.session.pop('movement_recommendation_prefill',None) if request.method=='GET' and request.GET.get('from_recommendations')=='1' else None
    recommendation_day=timezone.localdate()
    recommendation_kind=request.POST.get('recommendation_kind','') if request.method=='POST' else ''
    arrival_recommendation_form=departure_recommendation_form=None
    selected_camp_ids=[selected.pk for selected in selected_camps]
    if movements:
        arrival_recommendation_form=MovementRecommendationForm(request.POST if workflow_action=='recommendation_add' and recommendation_kind=='ARRIVAL' else None,
            company=request.user.company,day=recommendation_day,kind='ARRIVAL',prefix='arrival')
        departure_recommendation_form=MovementRecommendationForm(request.POST if workflow_action=='recommendation_add' and recommendation_kind=='DEPARTURE' else None,
            company=request.user.company,day=recommendation_day,kind='DEPARTURE',prefix='departure')
        arrival_recommendation_form.fields['camp'].queryset=arrival_recommendation_form.fields['camp'].queryset.filter(pk__in=selected_camp_ids)
        departure_recommendation_form.fields['camp'].queryset=departure_recommendation_form.fields['camp'].queryset.filter(pk__in=selected_camp_ids)
    def recommendation_redirect(name):
        return redirect(reverse('personnel:'+name)+'?'+dispatcher_scope_query)
    if request.method=='POST' and workflow_action=='recommendation_add':
        recommendation_form=arrival_recommendation_form if recommendation_kind=='ARRIVAL' else departure_recommendation_form if recommendation_kind=='DEPARTURE' else None
        if recommendation_form is None:messages.error(request,'Неизвестное направление рекомендации.')
        elif recommendation_form.is_valid():
            from .movement_recommendations import add
            try:count=add(request.user,recommendation_kind,recommendation_form.cleaned_data['employees'],recommendation_form.cleaned_data['camp'],recommendation_form.cleaned_data['planned_on'])
            except ValidationError as exc:recommendation_form.add_error(None,'; '.join(exc.messages))
            else:
                messages.success(request,f'Рекомендации добавлены. Сотрудников: {count}.')
                return recommendation_redirect('arrivals' if recommendation_kind=='ARRIVAL' else 'departures')
    if request.method=='POST' and (workflow_action in {'recommendation_remove','recommendation_request'} or request.POST.get('request_one')):
        from .movement_recommendations import _date_field,decode,exclude
        tokens=[request.POST['request_one']] if request.POST.get('request_one') else request.POST.getlist('recommendations')
        action='recommendation_request' if workflow_action=='recommendation_request' or request.POST.get('request_one') else 'recommendation_remove'
        try:
            if action=='recommendation_request':
                decoded=[decode(token,request.user.company) for token in dict.fromkeys(tokens)]
                if not decoded:raise ValidationError('Выберите хотя бы одного сотрудника.')
                camps_found={camp.pk for _,_,camp,_ in decoded}
                kinds_found={route_kind for route_kind,_,_,_ in decoded}
                if len(kinds_found)!=1:raise ValidationError('В одном пакете выберите только заезд или только выезд.')
                if len(camps_found)>1:
                    from .movement_recommendations import create_requests
                    count=create_requests(request.user,tokens,request.POST)
                    messages.success(request,f'Создан единый пакет заявок: сотрудников {count}, местонахождений {len(camps_found)}. Заявки разделены по своим местонахождениям и датам.')
                    return redirect('personnel:my_movement_requests')
                dates=[]
                for route_kind,person,item_camp,planned_on in decoded:
                    raw_date=request.POST.get(_date_field(route_kind,person.pk,item_camp.pk))
                    selected_date=forms.DateField().clean(raw_date) if raw_date else max(planned_on,timezone.localdate())
                    if selected_date<timezone.localdate():raise ValidationError(f'Дата поездки для {person.display_name} не может быть прошедшей.')
                    dates.append(selected_date)
                prefill_date=dates[0] if len(set(dates))==1 else timezone.localdate()
                route_kind=decoded[0][0];item_camp=decoded[0][2]
                request.session['movement_recommendation_prefill']={'kind':route_kind,'camp':item_camp.pk,'date':prefill_date.isoformat(),
                    'employees':[person.employee_id for _,person,_,_ in decoded if person.employee_id],
                    'scope':signing.dumps(tokens,salt='personnel-recommendation-draft',compress=True)}
                params=urlencode({'action':route_kind,'camp':item_camp.pk,'date':prefill_date.isoformat(),'from_recommendations':'1'})
                return redirect(reverse('personnel:movements')+'?'+params+'#movement')
            count=exclude(request.user,tokens)
        except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
        else:
            messages.success(request,f'Из рекомендаций убрано сотрудников: {count}.')
            return recommendation_redirect('arrivals' if recommendation_kind!='DEPARTURE' else 'departures')
    prefill_employees=recommendation_prefill.get('employees',[]) if recommendation_prefill else []
    prefill_scope=recommendation_prefill.get('scope','') if recommendation_prefill else ''
    form=MovementForm(request.POST if request.method=='POST' and workflow_action=='move' else None,company=request.user.company,camp=camp,day=day,fixed_employee=fixed_employee,allow_direct=direct_role,lightweight=not movements,
        initial={'personal_scope':personal_token,'recommendation_scope':prefill_scope,'kind':kind,'date':day,'camp':None if request.GET.get('choose_camp')=='1' and kind=='ARRIVAL' else camp.pk,'snapshot':housing.movement_snapshot(request.user),'employees':prefill_employees or ([selected_employee] if selected_employee.isdigit() else [])})
    mark('forms')
    movement_exclusions=[]
    if request.method=='POST' and workflow_action=='move' and form.is_valid():
        try:
            from uuid import uuid4
            selected=form.cleaned_data['employees'];arrival=form.cleaned_data['kind']=='ARRIVAL'
            people=[] if arrival else list(Person.objects.filter(company=request.user.company,employee__in=selected))
            direct=bool(form.cleaned_data.get('direct_fact'))
            operation=housing.move if direct else housing.request_moves
            options={'setup_direct':True} if direct else {'approval_batch':uuid4(),'defer_batch_task':True}
            if not direct:
                from apps.accounts.approval_routes import ensure_template
                movement_template=ensure_template(request.user.company,'MOVEMENT',request.user)
                if any(key.startswith('approval_') for key in request.POST):
                    options['approval_selections']={stage.code:request.POST.getlist('approval_'+stage.code)
                        for stage in movement_template.stages.filter(is_active=True)}
                phone_by_employee={}
                for employee in selected:
                    field_name=f'phone_{employee.pk}'
                    phone=' '.join(request.POST.get(field_name,employee.phone or '').split())
                    if field_name in request.POST and not phone:raise ValidationError(f'{employee.display_name}: укажите актуальный номер телефона.')
                    if len(phone)>80:raise ValidationError(f'{employee.display_name}: номер телефона слишком длинный.')
                    phone_by_employee[str(employee.pk)]=phone
                options['phone_by_employee']=phone_by_employee
            common={'target':form.cleaned_data.get('target'),'comment':form.cleaned_data['comment'],'snapshot':form.cleaned_data['snapshot'],**options}
            @transaction.atomic
            def save_selected_movements():
                # A departure can have an individual destination/base city for
                # every employee, so it is persisted one row at a time.  Keep
                # the complete package in one outer transaction: approval mail
                # is queued with transaction.on_commit() and must not see/send
                # the package while only its first employee has been saved.
                if form.cleaned_data['kind']=='DEPARTURE':
                    saved=[];exclusions=[]
                    for employee in selected:
                        destination=request.POST.get(f'departure_destination_{employee.pk}','')
                        if destination not in {'REST','DISMISSAL'}:
                            raise ValidationError(f'{employee.display_name}: выберите причину выезда.')
                        city_name='' if direct else departure_base_city(request,employee)
                        employee_people=[person for person in people if person.employee_id==employee.pk]
                        departure_options={'departure_destination':destination,**common}
                        if not direct:departure_options['base_city']=city_name
                        part_saved,part_excluded=housing.process_moves_partially(operation,request.user,'DEPARTURE',camp,form.cleaned_data['date'],employee_people,
                            employees=[employee],**departure_options)
                        saved.extend(part_saved);exclusions.extend(part_excluded)
                else:
                    saved,exclusions=housing.process_moves_partially(operation,request.user,form.cleaned_data['kind'],camp,form.cleaned_data['date'],people,
                        employees=selected,departure_destination='REST',**common)
                if saved and not direct:
                    from .departure_workflow import create_approval
                    first=MovementReviewRequest.objects.filter(company=request.user.company,approval_batch=options['approval_batch']).order_by('pk').first()
                    create_approval(first)
                return saved,exclusions
            saved,movement_exclusions=save_selected_movements()
        except (ValidationError,IntegrityError) as exc:form.add_error(None,'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Размещение изменилось одновременно с вашим вводом. Обновите список.')
        else:
            count=len(saved)
            if direct and arrival and saved:
                from .arrival_assignment import prompt
                prompt(request, CampStay.objects.filter(company=request.user.company, camp=camp,
                       arrived_on=form.cleaned_data['date'], cancelled_at=None, person__employee__in=saved))
            if not direct and form.cleaned_data.get('recommendation_scope'):
                try:recommendation_tokens=signing.loads(form.cleaned_data['recommendation_scope'],salt='personnel-recommendation-draft',max_age=12*3600)
                except signing.BadSignature:recommendation_tokens=[]
                if recommendation_tokens:
                    from .movement_recommendations import decode,exclude
                    for token in recommendation_tokens:
                        origin_kind,origin_person,origin_camp,origin_day=decode(token,request.user.company)
                        MovementReviewRequest.objects.filter(company=request.user.company,approval_batch=options['approval_batch'],
                            person=origin_person,kind=origin_kind).update(recommendation_planned_on=origin_day)
                    exclude(request.user,recommendation_tokens)
            messages.success(request,(f'Сохранено фактических перемещений: {count}.' if direct else f'Создано заявок и отправлено на согласование: {count}.')+f' Исключено: {len(movement_exclusions)}.')
            for row in movement_exclusions:messages.warning(request,f'{row["employee"].display_name}: {row["reason"]}')
            from .rotation_calendar import cycle_definition,effective_schedule
            missing=0
            for person in Person.objects.filter(company=request.user.company,employee__in=saved).select_related('employee','schedule_slot__pattern'):
                assigned=effective_schedule(housing.schedule_slot(person),person)
                if not (assigned and assigned.pattern_id and cycle_definition(assigned.pattern)):missing+=1
            if missing:messages.warning(request,f'У {missing} сотрудников цикл вахта/отдых не задан. Укажите его через «Изменить график»; прогноз для них пока не пересчитан.')
            if not movement_exclusions:
                if not direct:return redirect('personnel:my_movement_requests')
                return redirect((reverse('personnel:movements')+'?camp='+str(camp.pk)+'&date='+str(form.cleaned_data['date'])+'#movement') if request.resolver_match.url_name=='movements' else camp_url(camp)+'#roster')
            retry=request.POST.copy();retry.setlist('employees',[str(row['employee'].pk) for row in movement_exclusions]);retry['snapshot']=housing.movement_snapshot(request.user)
            form=MovementForm(retry,company=request.user.company,camp=camp,day=day,fixed_employee=fixed_employee,allow_direct=request.user.role.code=='PERSONNEL_DISPATCHER')
    if movements:
        from .movement_recommendations import build
        recommendations=prepared_recommendations or build(request.user.company,recommendation_day,camps=selected_camps)
        events=HousingEvent.objects.filter(company=request.user.company).filter(Q(from_camp__in=selected_camps)|Q(to_camp__in=selected_camps)).select_related('person','from_camp','to_camp','recorded_by')[:50]
        from apps.accounts.approval_routes import ensure_template
        from apps.accounts.approval_assignments import assignments
        movement_template=ensure_template(request.user.company,'MOVEMENT',request.user)
        movement_route_fields=[]
        scope_camp=camp
        if form.is_bound and form.is_valid():
            scope_camp=(form.cleaned_data.get('target') if form.cleaned_data.get('kind')=='TRANSFER'
                else form.cleaned_data.get('camp')) or camp
        for stage in movement_template.stages.filter(is_active=True).prefetch_related('position_groups'):
            pool_rows=assignments(request.user.company,'MOVEMENT',stage.code,camp=scope_camp)
            if stage.code == 'MECHANIZATION' and not pool_rows:
                continue
            from apps.accounts.approval_availability import can_override, personnel_choices
            movement_route_fields.append({'stage':stage, 'choices':personnel_choices(request, stage, pool_rows),
                                 'manual':can_override(request.user, request.user.company)})
        return render(request,template,{**extra,'rotation_filter':selector,'day':day,'camp':camp,'camps':camps,'selected_camps':selected_camps,'form':form,'events':events,
            'movement_exclusions':movement_exclusions,
            'movement_approval_route_fields':movement_route_fields,
            'arrival_recommendations':recommendations['ARRIVAL'],'departure_recommendations':recommendations['DEPARTURE'],
            'arrival_recommendation_count':len(recommendations['ARRIVAL']),'departure_recommendation_count':len(recommendations['DEPARTURE']),
            'arrival_recommendation_form':arrival_recommendation_form,'departure_recommendation_form':departure_recommendation_form,**housing.movement_window_context(request.user,day)})
    values=selector.cleaned_data
    selected_camp_list=list(selected_camps)
    base_rows,days,_=rotation_rows(request.user.company,selected_camp_list,day,construction_object=values.get('construction_object'),include_unassigned=not values.get('construction_object') and not values.get('camps'))
    from .rotation import filter_rotation_rows,positions_in_rows,filter_position,rotation_stats as count_rotation
    rows=filter_rotation_rows(base_rows,query=values.get('q',''),state=values.get('state',''))
    available=positions_in_rows(request.user.company,rows)
    selector.fields['position'].queryset=available
    if values.get('position') and not available.filter(pk=values['position'].pk).exists():
        values['position']=None;selector.data=selector.data.copy();selector.data['position']=''
        messages.info(request,'Фильтр должности сброшен: её нет в текущей выборке.')
    rows=filter_position(rows,values.get('position'));rotation_stats=count_rotation(rows)
    if values.get('state'):
        summary_rows=filter_position(filter_rotation_rows(base_rows,query=values.get('q','')),values.get('position'));summary_stats=count_rotation(summary_rows)
    else:summary_rows=rows;summary_stats=rotation_stats.copy()
    # Same-day transfers out are absent from the current-camp roster but still
    # belong in the selected day's departures card.
    departing_rows=filter_rotation_rows(base_rows,query=values.get('q',''),state='DEPARTING')
    summary_stats['departing']=len(filter_position(departing_rows,values.get('position')))
    mark('rotation')
    from .rotation import status_indicator
    for row in rows:row['status_tone'],row['status_caption'],row['status_help']=status_indicator(row)
    # The calendar is a forecast through the end of the following year.
    calendar_start=day.replace(day=1);calendar_end=date(day.year+1,12,31)
    fragment=request.GET.get('calendar_fragment')=='1'
    calendar_dates=[];calendar_months=[]
    roster_params=request.GET.copy();roster_params.pop('date',None)
    calendar_params=roster_params.copy();calendar_params['calendar_fragment']='1';calendar_params.pop('calendar_page',None);calendar_params.pop('calendar_person',None)
    rotation_calendar_url=request.path+'?'+calendar_params.urlencode()
    if fragment:
        from django.core.paginator import Paginator
        paginator=Paginator(rows,50);page_number=request.GET.get('calendar_page')
        wanted=request.GET.get('calendar_person','')
        if wanted.isdigit():
            index=next((i for i,row in enumerate(rows) if row.get('person') and row['person'].pk==int(wanted)),None)
            if index is not None:page_number=index//50+1
        calendar_page=paginator.get_page(page_number)
        calendar_dates=[calendar_start+timedelta(days=n) for n in range((calendar_end-calendar_start).days+1)]
        for current in calendar_dates:
            if not calendar_months or calendar_months[-1]['start'].month!=current.month:calendar_months.append({'start':current,'span':0})
            calendar_months[-1]['span']+=1
        from .rotation_calendar import stays_by_person
        history=None
        for row in calendar_page:
            values_calendar=None
            if values_calendar is None:
                if history is None:history=stays_by_person(request.user.company)
                values_calendar=calendar_for(row.get('schedule_slot') or row.get('slot'),person=row.get('person'),start=calendar_start,end=calendar_end,stays=history.get(row['person'].pk,[]) if row.get('person') else [])
            row['calendar_codes']=[values_calendar.get(str(current),'') for current in calendar_dates]
        return render(request,'personnel/_rotation_calendar.html',{'rows':calendar_page.object_list,'day':day,'calendar_start':calendar_start,'calendar_end':calendar_end,'calendar_dates':calendar_dates,'calendar_months':calendar_months,'calendar_page':calendar_page,'calendar_query':calendar_params.urlencode()})
    events=HousingEvent.objects.filter(company=request.user.company).filter(Q(from_camp__in=selected_camps)|Q(to_camp__in=selected_camps)).select_related('person','from_camp','to_camp','recorded_by')[:50]
    from .housing_plan import monthly_plan,position_headers,summary_metrics
    plan_context=monthly_plan(request.user,camp,day,camps=selected_camps,construction_object=values.get('construction_object'))
    position_groups=position_headers(request.user.company,rows,plan_context,query=values.get('q',''),position=values.get('position'),state=values.get('state',''))
    summary_position_groups=position_groups if not values.get('state') else position_headers(request.user.company,summary_rows,plan_context,query=values.get('q',''),position=values.get('position'))
    def normalized_position(value):return ' '.join(str(value).split()).casefold()
    summary_by_position={normalized_position(group['name']):group['summary'] for group in summary_position_groups}
    for group in position_groups:
        group['summary']=summary_by_position.get(normalized_position(group['name']),group['summary'])
    plan_context['housing_summary']=summary_metrics(summary_stats,summary_position_groups,plan_context['housing_plan_months'])
    plan_context['housing_summary_stats']=summary_stats
    mark('plan')
    def summary_url(state=''):
        params=request.GET.copy()
        for key in ['calendar_fragment','calendar_page','calendar_person','roster_page']:params.pop(key,None)
        if state:params['state']=state
        else:params.pop('state',None)
        query=params.urlencode()
        return ('?'+query if query else request.path)+'#roster'
    plan_context['housing_summary_links']={
        'assigned':summary_url(),
        'on_shift':summary_url('MV'),
        'vacancies':summary_url('VACANCY'),
        'arriving':summary_url('ARRIVING'),
        'departing':summary_url('DEPARTING'),
        'rest':summary_url('MO'),
    }
    recruitment_by_position={}
    for recruitment in extra.get('recruitment_requests',[]):
        recruitment_by_position.setdefault(normalized_position(recruitment.position),[]).append(recruitment)
    existing_positions={normalized_position(group['name']) for group in position_groups}
    for key,recruitments in recruitment_by_position.items():
        if key in existing_positions:continue
        label=recruitments[0].position
        if values.get('position') and normalized_position(values['position'].name)!=key:continue
        if values.get('q') and values['q'].casefold() not in label.casefold() and not any(
            values['q'].casefold() in candidate.full_name.casefold() for recruitment in recruitments for candidate in recruitment.candidates.all()):continue
        empty_group={'name':label,'rows':[],'plans':[],'labor_group':'Без группы','assignment_initial':{},
            'people':0,'working':0,'on_shift':0,'travelling':0,'rest':0,'vacancies':0,'arriving':0,'departing':0,'no_schedule':0,'unknown':0,
            'uid':len(position_groups)+1}
        empty_group['summary']=summary_metrics(empty_group,[empty_group],plan_context['housing_plan_months'])
        position_groups.append(empty_group)
    for group in position_groups:
        group['recruitment_requests']=recruitment_by_position.get(normalized_position(group['name']),[])
    from .housing_plan import roster_sections
    from django.core.paginator import Paginator
    roster_view='groups' if raw.get('roster_view')=='groups' else 'positions'
    view_links=[]
    for value,label in [('positions','По должностям'),('groups','По группам должностей')]:
        params=roster_params.copy();params['roster_view']=value
        view_links.append({'value':value,'label':label,'url':'?'+params.urlencode()+'#roster'})
    sections=roster_sections(position_groups,roster_view=='groups',request.user.company)
    roster_page=Paginator(sections,12).get_page(request.GET.get('roster_page'))
    mark('grouping')
    roster_page_params=roster_params.copy();roster_page_params.pop('roster_page',None)
    from apps.projects.models import ConstructionObject
    objects=ConstructionObject.objects.filter(company=request.user.company,housing_camps__in=selected_camps).distinct()
    from .lodging_views import summary_context
    plan_context.update(summary_context(request.user,camp,day,camps=selected_camps))
    from .movement_recommendations import build as build_recommendations
    # Recommendation tabs keep the roster's current project/VZhG scope.  Their
    # counters must describe that same destination so the number in navigation
    # matches the rows shown after the user opens a tab.
    navigation_recommendations=build_recommendations(request.user.company,recommendation_day,camps=selected_camps,rows=base_rows)
    people_counts=Person.objects.filter(company=request.user.company).aggregate(
        unknown=Count('pk',filter=Q(stays__isnull=True,housing_events__isnull=True),distinct=True),
        unlinked=Count('pk',filter=Q(employee=None),distinct=True))
    mark('navigation')
    response=render(request,template,{**extra,**plan_context,'rotation_filter':selector,'rotation_stats':rotation_stats,'position_groups':position_groups,'selected_camps':selected_camps,
        'roster_view':roster_view,'roster_view_links':view_links,'roster_sections':roster_page.object_list,'roster_page':roster_page,'roster_page_query':roster_page_params.urlencode(),'dispatcher_scope_query':dispatcher_scope_query,
        'camp':camp,'camps':camps,'day':day,'rows':rows,'dates':days,'form':form,'query':values.get('q',''),
        'roster_query':roster_params.urlencode(),'rotation_calendar_url':rotation_calendar_url,'calendar_dates':calendar_dates,'calendar_months':calendar_months,'calendar_start':calendar_start,'calendar_end':calendar_end,'events':events,'total':rotation_stats['people'],'objects':objects,
        'unknown_count':people_counts['unknown'],'unlinked_count':people_counts['unlinked'],
        'arrival_recommendation_count':len(navigation_recommendations['ARRIVAL']),'departure_recommendation_count':len(navigation_recommendations['DEPARTURE']),**window_context(request.user,day)})
    mark('render');response['Server-Timing']=', '.join(f'{name};dur={value:.1f}' for name,value in timings.items())
    elapsed=(perf_counter()-started)*1000
    if elapsed>=1000:PERFORMANCE.warning('personnel dispatcher %.0f ms: %s',elapsed,{key:round(value) for key,value in timings.items()})
    return response


def review_request_context(request,row_limit=1000):
    from django.db.models import Case,DateField,IntegerField,Value,When
    from django.db.models.functions import Coalesce
    from core.permissions import role_code
    from apps.projects.models import Project
    tab='departure' if request.GET.get('kind')=='departure' else 'arrival'
    sort=request.GET.get('sort','created_desc')
    sort_options=[('created_desc','Новые заявки сверху'),('created_asc','Старые заявки сверху'),('name_asc','ФИО: А–Я'),('name_desc','ФИО: Я–А'),('position_asc','Должность: А–Я'),('position_desc','Должность: Я–А'),('project_asc','Проект: А–Я'),('project_desc','Проект: Я–А'),('movement_asc','Дата заезда / выезда: ранние сверху'),('movement_desc','Дата заезда / выезда: поздние сверху'),('status_asc','Статус: А–Я'),('status_desc','Статус: Я–А')]
    if sort not in dict(sort_options):sort='created_desc'
    raw_date=request.GET.get('date','').strip();filter_date=None
    if raw_date:
        try:filter_date=forms.DateField().clean(raw_date)
        except ValidationError:raw_date=''
    query=' '.join(request.GET.get('q','').split())
    raw_project=request.GET.get('project','').strip();project_id=int(raw_project) if raw_project.isdigit() else None
    raw_camp=request.GET.get('camp','').strip();camp_id=int(raw_camp) if raw_camp.isdigit() else None
    persisted_statuses=dict(MovementReviewRequest.STATUSES)
    lifecycle_statuses=dict(MovementReviewRequest.LIFECYCLE_STAGES)
    status=request.GET.get('status','').strip()
    if status not in persisted_statuses and status not in lifecycle_statuses:status=''
    sources=dict(MovementReviewRequest.SOURCES);source=request.GET.get('source','').strip()
    if source not in sources:source=''
    overdue=request.GET.get('overdue')=='1';today=timezone.localdate()
    base=MovementReviewRequest.objects.filter(company=request.user.company)
    qs=base.filter(kind='ARRIVAL') if tab=='arrival' else base.exclude(kind='ARRIVAL')
    if filter_date:
        qs=qs.filter(Q(requested_movement_date=filter_date)|Q(requested_movement_date__isnull=True,movement_date=filter_date))
    if query:
        qs=qs.filter(Q(person__full_name__icontains=query)|Q(person__employee__last_name__icontains=query)|
            Q(person__employee__first_name__icontains=query)|Q(person__employee__middle_name__icontains=query)|
            Q(planning_position_name__icontains=query)|Q(position_name__icontains=query)|Q(site__icontains=query)|
            Q(base_city__icontains=query)|Q(phone__icontains=query)|Q(request_number__icontains=query)|Q(note__icontains=query))
    if project_id:qs=qs.filter(Q(construction_object__project_id=project_id)|Q(site_object__project_id=project_id))
    if camp_id:qs=qs.filter(to_camp_id=camp_id) if tab=='arrival' else qs.filter(from_camp_id=camp_id)
    if source:qs=qs.filter(source=source)
    # The filter and the badge must compare the same deadline. A purchased ticket
    # changes the date of arrival in Dudinka, not the original date at the site.
    qs=qs.annotate(effective_request_date=Coalesce('requested_movement_date','movement_date')).annotate(
        review_due_date=Case(
            When(status='PEREVAKHTA',kind='ARRIVAL',tickets_ready=True,hub_arrived_on__isnull=True,
                 then='movement_date'),
            When(status__in=['OPEN','PENDING_APPROVAL','RETURNED','PEREVAKHTA'],hub_arrived_on__isnull=True,
                 then='effective_request_date'),
            When(status='AT_HUB',hub_departed_on__isnull=True,then='planned_hub_departure_date'),
            When(status='EN_ROUTE',kind='ARRIVAL',final_arrived_on__isnull=True,then='effective_request_date'),
            output_field=DateField()))
    if overdue:qs=qs.filter(review_due_date__lt=today)
    # Lifecycle cards split the broad database statuses into the actual steps
    # visible to users.  Keep persisted status parameters working for old links.
    hub_zup=Q(kind='ARRIVAL',employment_kind='NEW',person__employee__isnull=True)
    lifecycle_queries={
        'DRAFT':Q(status='OPEN',source='DISPATCHER',approved_at__isnull=True),
        'REVIEW':Q(status='OPEN')&(~Q(source='DISPATCHER')|Q(approved_at__isnull=False)),
        'RETURNED':Q(status='RETURNED'),
        'TICKETS':Q(status='PEREVAKHTA',kind='ARRIVAL',tickets_ready=False),
        'HUB_ARRIVAL':Q(status='PEREVAKHTA')&~Q(kind='ARRIVAL',tickets_ready=False),
        'HUB_PROCESSING':Q(status='AT_HUB')&(Q(clearance_ready=False)|hub_zup),
        'HUB_READY':Q(status='AT_HUB',clearance_ready=True)&~hub_zup,
        'EN_ROUTE':Q(status='EN_ROUTE'),'COMPLETED':Q(status__in=['COMPLETED','ACCEPTED']),
        'CANCELLED':Q(status='CANCELLED'),
    }
    approval_stages={'APPROVAL_FIRST','APPROVAL_PEREVAKHTA','APPROVAL_PARALLEL'}
    status_scope=qs
    if status in lifecycle_queries:qs=qs.filter(lifecycle_queries[status])
    elif status in approval_stages:qs=qs.filter(status='PENDING_APPROVAL')
    elif status in persisted_statuses:qs=qs.filter(status=status)
    ordering={'created_desc':['-created_at','-pk'],'created_asc':['created_at','pk'],'name_asc':['person__full_name','pk'],'name_desc':['-person__full_name','-pk'],
        'position_asc':['planning_position_name','person__full_name','pk'],'position_desc':['-planning_position_name','person__full_name','pk'],
        'project_asc':['construction_object__name','person__full_name','pk'],'project_desc':['-construction_object__name','person__full_name','pk'],
        'movement_asc':['effective_request_date','pk'],'movement_desc':['-effective_request_date','-pk'],'status_asc':['status','pk'],'status_desc':['-status','-pk']}[sort]
    ordered_rows=qs.select_related('person__employee','from_camp','to_camp','construction_object__project','site_object__project','requested_by','cancelled_by','event').annotate(
        cancelled_order=Case(When(status='CANCELLED',then=Value(1)),default=Value(0),output_field=IntegerField())).order_by('cancelled_order',*ordering)
    if status in approval_stages:
        rows=[row for row in ordered_rows if row.lifecycle_stage_code()==status]
        if row_limit is not None:rows=rows[:row_limit]
    else:rows=list(ordered_rows if row_limit is None else ordered_rows[:row_limit])
    user_role=role_code(request.user)
    for row in rows:
        row.overdue_days=max(0,(today-row.review_due_date).days) if row.review_due_date else 0
        row.is_overdue=bool(row.overdue_days)
        row.can_cancel=user_role in {'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'} and not (user_role=='PERSONNEL_DISPATCHER' and row.has_approved_stage()) and row.status not in {'AT_HUB','EN_ROUTE','COMPLETED','CANCELLED'} and not row.event_id and not row.hub_arrived_on
        row.can_restore=user_role=='ADMIN' and row.status=='CANCELLED' and not row.pool_candidate_id and not row.event_id and not row.hub_arrived_on and not row.hub_departed_on and not row.final_arrived_on
        row.can_delete=user_role=='ADMIN' and row.status=='CANCELLED' and not row.event_id and not row.hub_arrived_on and not row.hub_departed_on and not row.final_arrived_on
    dispatcher_rows=[row for row in rows if row.source=='DISPATCHER']
    excel_rows=[row for row in rows if row.source=='EXCEL' and row.status not in {'COMPLETED','ACCEPTED','CANCELLED'}]
    excel_history=[row for row in rows if row.source=='EXCEL' and row.status in {'COMPLETED','ACCEPTED','CANCELLED'}]
    counts=base.aggregate(
        arrival=Count('pk',filter=Q(kind='ARRIVAL')&~Q(status='CANCELLED')),
        departure=Count('pk',filter=~Q(kind='ARRIVAL')&~Q(status='CANCELLED')),
        opened=Count('pk',filter=Q(status='OPEN')))
    filter_values={'q':query,'date':raw_date,'project':raw_project if project_id else '',
        'camp':raw_camp if camp_id else '','status':status,'source':source,'overdue':'1' if overdue else ''}
    filter_query=urlencode({key:value for key,value in filter_values.items() if value})
    export_params=request.GET.copy();export_params['kind']=tab;export_params['sort']=sort;export_params['export']='xlsx'
    summary_query=urlencode({key:value for key,value in filter_values.items() if key in {'date','project','camp','source'} and value})
    stage_counts_raw=status_scope.aggregate(total=Count('pk'),**{
        f'stage_{code.lower()}':Count('pk',filter=condition) for code,condition in lifecycle_queries.items()
    })
    stage_counts={code:stage_counts_raw.get(f'stage_{code.lower()}',0) for code,_ in MovementReviewRequest.LIFECYCLE_STAGES}
    for pending in status_scope.filter(status='PENDING_APPROVAL').select_related('person__employee').only(
            'status','approval_route','person__employee'):
        code=pending.lifecycle_stage_code();stage_counts[code]=stage_counts.get(code,0)+1
    status_cards=[]
    for code,label in [('', 'Все заявки'),*MovementReviewRequest.LIFECYCLE_STAGES]:
        params=request.GET.copy()
        if code:params['status']=code
        else:params.pop('status',None)
        status_cards.append({'code':code,'label':label,'count':stage_counts_raw['total'] if not code else stage_counts.get(code,0),
            'active':status==code,'url':'?'+params.urlencode()+'#movement-requests'})
    return {'personnel_section':'reviews','movement_review_requests':rows,'dispatcher_review_requests':dispatcher_rows,'excel_review_requests':excel_rows,'excel_history_requests':excel_history,'review_tab':tab,'review_arrival':tab=='arrival','review_date':raw_date,'review_sort':sort,'review_sort_options':sort_options,
        'review_query':query,'review_project':project_id,'review_camp':camp_id,'review_status':status,'review_source':source,
        'review_overdue':overdue,
        'dispatcher_has_cancellations':any(row.status=='CANCELLED' for row in dispatcher_rows),
        'excel_history_has_cancellations':any(row.status=='CANCELLED' for row in excel_history),
        'review_projects':Project.objects.filter(company=request.user.company).order_by('name','pk'),
        'review_camps':Camp.objects.filter(company=request.user.company).order_by('name','pk'),
        'review_statuses':MovementReviewRequest.LIFECYCLE_STAGES,'review_status_cards':status_cards,'review_sources':MovementReviewRequest.SOURCES,
        'review_filter_query':filter_query,'review_summary_query':summary_query,'review_has_filters':bool(filter_query),
        'review_export_query':export_params.urlencode(),'review_can_restore':user_role=='ADMIN',
        'movement_cancellation_kinds':MovementReviewRequest.CANCELLATION_KINDS,
        'arrival_review_requests':rows if tab=='arrival' else [],'departure_review_requests':rows if tab=='departure' else [],
        'arrival_review_count':counts['arrival'],'departure_review_count':counts['departure'],
        'movement_review_open_count':counts['opened']}


def movement_summary_requests(company,days,project_id=None,camp_id=None,source=''):
    days=list(days)
    requests=MovementReviewRequest.objects.filter(company=company).exclude(
        status__in=['COMPLETED','ACCEPTED','CANCELLED']).filter(
        Q(requested_movement_date__in=days)|Q(requested_movement_date__isnull=True,movement_date__in=days))
    if project_id:requests=requests.filter(Q(construction_object__project_id=project_id)|Q(site_object__project_id=project_id))
    if camp_id:requests=requests.filter(Q(kind='ARRIVAL',to_camp_id=camp_id)|(
        ~Q(kind='ARRIVAL')&Q(from_camp_id=camp_id)))
    if source in dict(MovementReviewRequest.SOURCES):requests=requests.filter(source=source)
    return requests


def movement_position_summary_data(company,day,project_id=None,camp_id=None,source=''):
    from .rotation import rotation_rows
    camps=Camp.objects.filter(company=company)
    if camp_id:camps=camps.filter(pk=camp_id)
    elif project_id:camps=camps.filter(object_links__construction_object__project_id=project_id).distinct()
    camps=list(camps.order_by('name','pk'))
    roster,_,_=rotation_rows(company,camps,day,include_unassigned=not project_id and not camp_id)
    summary={}
    def item(label):
        label=' '.join(str(label or '').split()) or 'Должность не указана';key=label.casefold()
        return summary.setdefault(key,{'position':label,'on_rest':0,'arrival_new':0,'arrival_staff':0,
            'arrival_other':0,'departure':0})
    for row in roster:
        if not row.get('person') or row.get('state')!='MO':continue
        assigned=row.get('assignment_object')
        if project_id and (not assigned or assigned.project_id!=project_id):continue
        item(row.get('position_label'))['on_rest']+=1
    requests=movement_summary_requests(company,[day],project_id,camp_id,source)
    values=requests.values('kind','status','employment_kind','planning_position_name','position_name','person__employee__position__name')
    for request_row in values:
        row=item(request_row['planning_position_name'] or request_row['position_name'] or request_row['person__employee__position__name'])
        if request_row['kind']=='ARRIVAL':
            if request_row['employment_kind']=='NEW':row['arrival_new']+=1
            elif request_row['employment_kind']=='STAFF':row['arrival_staff']+=1
            else:row['arrival_other']+=1
        elif request_row['status'] in {'OPEN','PENDING_APPROVAL','RETURNED','PEREVAKHTA'}:row['departure']+=1
    rows=sorted(summary.values(),key=lambda row:row['position'].casefold())
    for number,row in enumerate(rows,start=1):row['number']=number;row['total']=sum(row[key] for key in (
        'on_rest','arrival_new','arrival_staff','arrival_other','departure'))
    totals={key:sum(row[key] for row in rows) for key in ('on_rest','arrival_new','arrival_staff','arrival_other','departure')}
    return rows,totals,camps


def movement_status_summary_data(company,day,project_id=None,camp_id=None,source=''):
    tomorrow=day+timedelta(days=1)
    definitions=[('STAFF','Штат'),('NEW','Новый'),('REHIRE','Повторный приём'),
        ('TRANSFER','Перевод'),('BUSINESS_TRIP','Командировка')]
    rows={code:{'code':code,'label':label,'arrival_today':0,'arrival_tomorrow':0,
        'departure_today':0,'departure_tomorrow':0} for code,label in definitions}
    requests=movement_summary_requests(company,[day,tomorrow],project_id,camp_id,source).values(
        'kind','status','employment_kind','requested_movement_date','movement_date')
    for request_row in requests:
        code=request_row['employment_kind'] if request_row['employment_kind'] in rows else 'STAFF'
        movement_day=request_row['requested_movement_date'] or request_row['movement_date']
        suffix='today' if movement_day==day else 'tomorrow'
        if request_row['kind']=='ARRIVAL':rows[code][f'arrival_{suffix}']+=1
        elif request_row['status'] in {'OPEN','PENDING_APPROVAL','RETURNED','PEREVAKHTA'}:
            rows[code][f'departure_{suffix}']+=1
    result=list(rows.values())
    totals={key:sum(row[key] for row in result) for key in (
        'arrival_today','arrival_tomorrow','departure_today','departure_tomorrow')}
    return result,totals,tomorrow


@login_required
@require_http_methods(['GET'])
def movement_position_summary(request):
    from core.permissions import require_roles
    from apps.projects.models import Project
    require_roles(request.user,{'ADMIN','HR_HEAD','PEREVAKHTA_SPECIALIST'})
    try:day=forms.DateField().clean(request.GET.get('date') or timezone.localdate())
    except ValidationError:day=timezone.localdate()
    raw_project=request.GET.get('project','');project_id=int(raw_project) if raw_project.isdigit() else None
    raw_camp=request.GET.get('camp','');camp_id=int(raw_camp) if raw_camp.isdigit() else None
    source=request.GET.get('source','')
    if source not in dict(MovementReviewRequest.SOURCES):source=''
    rows,totals,selected_camps=movement_position_summary_data(request.user.company,day,project_id,camp_id,source)
    status_rows,status_totals,tomorrow=movement_status_summary_data(request.user.company,day,project_id,camp_id,source)
    export=request.GET.get('export')
    if export=='xlsx':
        values=[['№ п.п.','Должность','Кол-во сотрудников на МО','Поставлены на заезд (новые)',
            'Поставлены на заезд (штат)','Поставлены на заезд (перевод / командировка)','Планируются к выезду']]
        values.extend([[row['number'],row['position'],row['on_rest'],row['arrival_new'],row['arrival_staff'],
            row['arrival_other'],row['departure']] for row in rows])
        values.append(['','ИТОГО',totals['on_rest'],totals['arrival_new'],totals['arrival_staff'],
            totals['arrival_other'],totals['departure']])
        return workbook_response(f'movement-position-summary-{day}.xlsx','Сводка по должностям',values)
    if export=='status':
        values=[['Статус',f'Заявлено на заезд {day:%d.%m.%Y}',f'Заявлено на заезд {tomorrow:%d.%m.%Y}',
            f'Заявлено на выезд {day:%d.%m.%Y}',f'Заявлено на выезд {tomorrow:%d.%m.%Y}']]
        values.extend([[row['label'],row['arrival_today'],row['arrival_tomorrow'],row['departure_today'],
            row['departure_tomorrow']] for row in status_rows])
        values.append(['ИТОГО',status_totals['arrival_today'],status_totals['arrival_tomorrow'],
            status_totals['departure_today'],status_totals['departure_tomorrow']])
        return workbook_response(f'movement-status-summary-{day}.xlsx','Сводка по статусам',values)
    params={'date':day.isoformat(),'project':project_id or '','camp':camp_id or '','source':source}
    export_query=urlencode({**params,'export':'xlsx'})
    status_export_query=urlencode({**params,'export':'status'})
    return render(request,'personnel/movement_position_summary.html',{'personnel_section':'reviews','day':day,'rows':rows,
        'totals':totals,'tomorrow':tomorrow,'status_rows':status_rows,'status_totals':status_totals,
        'projects':Project.objects.filter(company=request.user.company).order_by('name','pk'),
        'camps':Camp.objects.filter(company=request.user.company).order_by('name','pk'),'selected_project':project_id,
        'selected_camp':camp_id,'selected_source':source,'sources':MovementReviewRequest.SOURCES,
        'selected_camps':selected_camps,'export_query':export_query,'status_export_query':status_export_query})


@login_required
def movement_reviews(request):
    from core.permissions import require_roles,role_code
    require_roles(request.user,{'ADMIN','HR_HEAD','PEREVAKHTA_SPECIALIST'})
    result=None
    action=request.POST.get('review_action','') if request.method=='POST' else ''
    if action=='import_excel':
        uploaded=request.FILES.get('movement_excel')
        if not uploaded:messages.error(request,'Выберите Excel-файл перевахты.')
        else:
            try:
                from .movement_excel_import import apply
                result=apply(request.user,uploaded.read())
                messages.success(request,f"Импорт завершён. Создано заявок: {result['created']}; по таблице участков заполнено: {result['site_mapped']}; сразу в историю: {result['archived']}; повторов пропущено: {result['duplicates']}; не сопоставлено сотрудников: {len(result['unmatched'])}.")
            except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
    elif action in {'bulk_export','bulk_cancel','bulk_restore'}:
        try:
            rows=selected_movement_review_rows(request)
            if action=='bulk_export':return movement_review_workbook(rows,'movement-selected.xlsx')
            stages={row.lifecycle_stage_code() for row in rows}
            if len(stages)!=1:raise ValidationError('Выберите заявки одного этапа.')
            reason=request.POST.get('bulk_reason','') if action=='bulk_cancel' else request.POST.get('restore_comment','')
            with transaction.atomic():
                if action=='bulk_cancel':
                    from .departure_workflow import cancel_request
                    cancellation_kind=request.POST.get('bulk_cancellation_kind') or 'OTHER'
                    for row in rows:cancel_request(request.user,row,reason,cancellation_kind)
                else:
                    if role_code(request.user)!='ADMIN':raise PermissionDenied('Восстановление доступно только администратору.')
                    from .departure_workflow import restore_cancelled_request
                    for row in rows:restore_cancelled_request(request.user,row,reason)
        except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
        else:
            messages.success(request,('Отменено' if action=='bulk_cancel' else 'Восстановлено')+f' заявок: {len(rows)}.')
        return redirect(movement_review_return_url(request))
    context=review_request_context(request,row_limit=None if request.GET.get('export')=='xlsx' else 1000)
    if request.GET.get('export')=='xlsx':
        direction='arrival' if context['review_arrival'] else 'departure'
        return movement_review_workbook(context['movement_review_requests'],f'movement-{direction}.xlsx')
    return render(request,'personnel/movement_reviews.html',{**context,'movement_import_result':result})


def selected_movement_review_rows(request):
    selected=[]
    for raw in request.POST.getlist('selected'):
        if raw.isdigit() and int(raw) not in selected:selected.append(int(raw))
    if not selected:raise ValidationError('Выберите хотя бы одну заявку.')
    if len(selected)>1000:raise ValidationError('За один раз можно обработать не более 1000 заявок.')
    found={row.pk:row for row in MovementReviewRequest.objects.filter(company=request.user.company,pk__in=selected).select_related(
        'person__employee','from_camp','to_camp','construction_object','site_object','requested_by','event')}
    if len(found)!=len(selected):raise ValidationError('Одна из выбранных заявок недоступна. Обновите страницу.')
    return [found[pk] for pk in selected]


def movement_review_return_url(request):
    from django.utils.http import url_has_allowed_host_and_scheme
    target=request.POST.get('next','')
    if target and url_has_allowed_host_and_scheme(target,allowed_hosts={request.get_host()},require_https=request.is_secure()):return target
    return reverse('personnel:movement_reviews')+'#movement-requests'


def movement_review_workbook(rows,filename):
    values=[['№','Направление','ФИО','Штат / новый / перевод','Должность ГПР/СМГ','Должность сотрудника',
        'Участок','Проект','Местонахождение','Базовый город','Телефон','Дата рождения','Серия и номер паспорта','№ заявки','Исходная дата заявки',
        'Маршрутная дата','Время','Выезд из ОП Дудинка','Вид транспорта','Статус','Источник','Комментарий','Создана']]
    for number,row in enumerate(rows,start=1):
        values.append([number,row.get_kind_display(),row.person.display_name,row.get_employment_kind_display(),
            row.planning_position_name,row.position_name,row.site,row.project_label(),
            str((row.to_camp if row.kind=='ARRIVAL' else row.from_camp) or ''),row.base_city,row.phone,row.birth_date,row.passport,row.request_number,
            row.requested_movement_date or row.movement_date,row.movement_date,row.travel_time,row.planned_hub_departure_date,row.get_hub_transport_display() if row.hub_transport else '',
            row.workflow_status_label(),row.get_source_display(),row.cancellation_reason if row.status=='CANCELLED' else row.note,
            row.created_at])
    return workbook_response(filename,'Заявки перевахты',values)


@login_required
@require_http_methods(['GET','POST'])
def movement_excel_sites(request):
    from core.permissions import require_roles
    require_roles(request.user,{'ADMIN','HR_HEAD','PEREVAKHTA_SPECIALIST'})
    action=request.POST.get('action','') if request.method=='POST' else ''
    mapping_id=((request.POST.get('mapping_id') if request.method=='POST' else request.GET.get('edit','')) or '').strip()
    if action=='bulk_assign':mapping_id=''
    instance=get_object_or_404(MovementExcelSiteMapping,company=request.user.company,pk=mapping_id) if mapping_id.isdigit() else None
    initial={'source_site':' '.join(request.GET.get('site','').split())} if not instance else None
    form=MovementExcelSiteMappingForm(request.POST if request.method=='POST' and action!='bulk_assign' else None,company=request.user.company,
        instance=instance or MovementExcelSiteMapping(company=request.user.company),initial=initial)
    bulk_form=MovementExcelSiteBulkMappingForm(request.POST if action=='bulk_assign' else None,company=request.user.company)
    selected_bulk_sites=[' '.join(value.split()) for value in request.POST.getlist('selected_sites') if value.strip()] if action=='bulk_assign' else []
    if action=='bulk_assign':
        valid=bulk_form.is_valid()
        selected_by_key={MovementExcelSiteMapping.normalize(value):value for value in selected_bulk_sites if len(value)<=250}
        if any(len(value)>250 for value in selected_bulk_sites):
            bulk_form.add_error(None,'Название одного из выбранных участков длиннее 250 символов. Настройте его отдельно.');valid=False
        if not selected_by_key:bulk_form.add_error(None,'Выберите хотя бы один участок в таблице.')
        if valid and selected_by_key:
            with transaction.atomic():
                existing={row.source_site_normalized:row for row in MovementExcelSiteMapping.objects.select_for_update().filter(
                    company=request.user.company,source_site_normalized__in=selected_by_key)}
                saved_rows=[];created=0;old_values=[]
                for key,source_site in selected_by_key.items():
                    mapping=existing.get(key)
                    old_values.append({'id':mapping.pk,'source_site':mapping.source_site,
                        'construction_object_id':mapping.construction_object_id,'camp_id':mapping.camp_id} if mapping else None)
                    if mapping is None:
                        mapping=MovementExcelSiteMapping(company=request.user.company,source_site=source_site);created+=1
                    mapping.construction_object=bulk_form.cleaned_data['construction_object']
                    mapping.camp=bulk_form.cleaned_data['camp'];mapping.full_clean();mapping.save();saved_rows.append(mapping)
                from .movement_excel_sites import apply_many_to_pending
                changed=apply_many_to_pending(saved_rows)
                from apps.audit.models import AuditLog
                AuditLog.objects.create(user=request.user,action='UPDATE',entity_type='personnel.MovementExcelSiteMapping',
                    entity_id='bulk',old_value={'mappings':old_values},new_value={
                        'mapping_ids':[row.pk for row in saved_rows],
                        'construction_object_id':bulk_form.cleaned_data['construction_object'].pk,
                        'camp_id':bulk_form.cleaned_data['camp'].pk,'pending_requests_updated':changed},
                    comment='Массово настроены соответствия участков Excel')
            messages.success(request,f'Привязано соответствий: {len(saved_rows)} (новых: {created}). Обновлено необработанных Excel-заявок: {changed}.')
            return redirect('personnel:movement_excel_sites')
    if request.method=='POST' and action!='bulk_assign' and form.is_valid():
        with transaction.atomic():
            saved=form.save()
            from .movement_excel_sites import apply_to_pending
            changed=apply_to_pending(saved)
            from apps.audit.models import AuditLog
            AuditLog.objects.create(user=request.user,action='UPDATE' if instance else 'CREATE',
                entity_type='personnel.MovementExcelSiteMapping',entity_id=str(saved.pk),
                new_value={'source_site':saved.source_site,'construction_object_id':saved.construction_object_id,
                    'camp_id':saved.camp_id,'pending_requests_updated':changed},
                comment='Настроено соответствие участка Excel')
        messages.success(request,f'Соответствие сохранено. Обновлено необработанных Excel-заявок: {changed}.')
        return redirect('personnel:movement_excel_sites')
    mappings=list(MovementExcelSiteMapping.objects.filter(company=request.user.company).select_related(
        'construction_object__project','construction_object__parent','camp'))
    by_source={row.source_site_normalized:row for row in mappings}
    source_rows=MovementReviewRequest.objects.filter(company=request.user.company,source='EXCEL').exclude(site='').values('site').annotate(total=Count('pk'))
    combined={}
    for row in source_rows:
        key=MovementExcelSiteMapping.normalize(row['site']);item=combined.setdefault(key,{'source_site':row['site'],'request_count':0})
        item['request_count']+=row['total']
    for mapping in mappings:combined.setdefault(mapping.source_site_normalized,{'source_site':mapping.source_site,'request_count':0})
    rows=[]
    for key,item in combined.items():rows.append({**item,'mapping':by_source.get(key)})
    query=' '.join(request.GET.get('q','').split())
    if query:
        needle=MovementExcelSiteMapping.normalize(query)
        rows=[row for row in rows if needle in MovementExcelSiteMapping.normalize(row['source_site']) or row['mapping'] and
            (needle in MovementExcelSiteMapping.normalize(row['mapping'].construction_object.name) or
             needle in MovementExcelSiteMapping.normalize(row['mapping'].camp.name))]
    rows.sort(key=lambda row:MovementExcelSiteMapping.normalize(row['source_site']))
    return render(request,'personnel/movement_excel_sites.html',{'personnel_section':'reviews','rows':rows,'form':form,
        'bulk_form':bulk_form,'selected_bulk_sites':selected_bulk_sites,'editing_mapping':instance,'query':query,
        'unmapped_count':sum(row['mapping'] is None for row in rows)})


@login_required
@require_http_methods(['POST'])
def movement_excel_site_delete(request,pk):
    from core.permissions import require_roles
    require_roles(request.user,{'ADMIN','HR_HEAD','PEREVAKHTA_SPECIALIST'})
    mapping=get_object_or_404(MovementExcelSiteMapping,company=request.user.company,pk=pk)
    label=mapping.source_site
    from apps.audit.models import AuditLog
    AuditLog.objects.create(user=request.user,action='DELETE',entity_type='personnel.MovementExcelSiteMapping',entity_id=str(mapping.pk),
        old_value={'source_site':mapping.source_site,'construction_object_id':mapping.construction_object_id,'camp_id':mapping.camp_id},
        comment='Удалено соответствие участка Excel')
    mapping.delete();messages.success(request,f'Соответствие для «{label}» удалено. Уже заполненные заявки не изменены.')
    return redirect('personnel:movement_excel_sites')


@transaction.atomic
def _save_movement_review(user, form, *, confirm, complete_details):
    """Commit details, approval routes, the shared task and its history together."""
    from .departure_workflow import approval_rows, create_approval, log
    row = form.instance
    if confirm and row.approval_batch:
        # Simultaneous confirmations must agree on which draft is the last one.
        batch = list(approval_rows(row).select_for_update().order_by('pk'))
        locked = next((item for item in batch if item.pk == row.pk), None)
    else:
        locked = MovementReviewRequest.objects.select_for_update().filter(company=user.company, pk=row.pk).first()
    if not locked or locked.status != row.status or (confirm and locked.status != 'OPEN'):
        raise ValidationError('Этап заявки уже изменился. Откройте её заново и проверьте статус.')

    for name in form._meta.fields:
        if name in form.cleaned_data:
            setattr(locked, name, form.cleaned_data[name])
    if locked.source == 'EXCEL' or 'construction_object' in form.changed_data:
        locked.site_object = form.instance.site_object
    camp = form.cleaned_data.get('camp')
    if locked.kind == 'ARRIVAL':
        locked.to_camp = camp
    else:
        locked.from_camp = camp
    # Keep the original site text from the Excel file.
    if locked.source != 'EXCEL' and (locked.site_object_id or 'construction_object' in form.changed_data):
        locked.site = locked.site_object.name if locked.site_object_id else ''
    selected_city = form.cleaned_data.get('base_city_choice')
    new_city = form.cleaned_data.get('new_base_city', '')
    if new_city:
        from .models import BaseCity
        from . import base_cities
        selected_city = base_cities.find(user.company, new_city, active=True) or BaseCity.objects.create(
            company=user.company, name=new_city)
    if selected_city:
        locked.base_city = selected_city.name

    # A transfer returns to OPEN after approval. It must not start another round.
    submit_draft = confirm and locked.source == 'DISPATCHER' and not locked.approved_at and not locked.approval_route
    if confirm:
        locked.reviewed_by = user
        locked.reviewed_at = timezone.now()
        if submit_draft:
            locked.status = 'PENDING_APPROVAL'
        elif locked.source == 'EXCEL':
            locked.status = 'PEREVAKHTA'
        else:
            locked.status = 'ACCEPTED'
    locked.save()
    if submit_draft:
        selections = {key.removeprefix('approval_'): form.data.getlist(key)
                      for key in form.data if key.startswith('approval_')} if locked.requested_by_id == user.pk else {}
        task = create_approval(locked, selections)
        log(locked, user, 'Черновик заполнен и подтверждён')
        message = ('Заявка отправлена на согласование.' if task else
                   'Данные сотрудника подтверждены. Для отправки пакета подтвердите остальные черновики.')
    elif confirm and locked.source == 'EXCEL':
        log(locked, user, 'Excel-заявка проверена', 'Согласование пройдено вне портала. Передано специалисту перевахты.')
        message = 'Excel-заявка проверена и передана в перевахту.'
    elif complete_details:
        log(locked, user, 'Данные поездки заполнены')
        message = 'Данные поездки заполнены. Можно переходить к фактическому маршруту.'
    else:
        message = 'Заявка перевахты подтверждена.' if confirm else 'Данные заявки сохранены.'
    return locked, submit_draft, message


def _show_missing_approvers(form, user):
    """Offer ambiguous choices after a failed launch without bypassing scope validation."""
    from apps.accounts.approval_routes import route_preview
    row = form.instance
    if row.source != 'DISPATCHER' or row.requested_by_id != user.pk:
        return
    if row.kind == 'ARRIVAL':
        row.to_camp = form.cleaned_data.get('camp')
    else:
        row.from_camp = form.cleaned_data.get('camp')
    try:
        stages = route_preview(row, 'MOVEMENT', actor=user)
    except ValidationError:
        # A broken route configuration has already been reported on the form.
        return
    unavailable = [stage['label'] for stage in stages if stage['missing'] and not stage['pool']]
    if unavailable:
        form.add_error(None, 'Нет доступных согласующих для выбранного объекта и местонахождения '
                       f'({", ".join(unavailable)}). Проверьте назначения и доступность сотрудников.')
    for stage in stages:
        if stage['missing'] and stage['pool']:
            form.fields['approval_' + stage['code']] = forms.MultipleChoiceField(
                label=stage['label'], required=False, widget=forms.SelectMultiple(attrs={'class':'form-select'}),
                choices=[(person.pk, person.full_name or person.username) for person in stage['pool']])


@login_required
@require_http_methods(['GET','POST'])
def movement_review_accept(request,pk):
    from core.permissions import require_roles,role_code
    require_roles(request.user,{'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','MANAGER','SITE_CHIEF','PEREVAKHTA_SPECIALIST','DUDINKA_HEAD','DUDINKA_SECURITY_DEPUTY','CHIEF_MECHANIC','PARAMEDIC','PERSONNEL_SPECIALIST','LABOR_ECONOMIST'})
    row_query=MovementReviewRequest.objects.select_related('person','from_camp','to_camp','event')
    if role_code(request.user)=='PERSONNEL_DISPATCHER':row_query=row_query.filter(requested_by=request.user)
    row=get_object_or_404(
        row_query
        .prefetch_related('workflow_events__actor'),
        pk=pk,company=request.user.company,
    )
    user_role=role_code(request.user)
    back=request.GET.get('back','')
    if back=='mine':back_url=reverse('personnel:my_movement_requests');back_label='В мои заявки'
    elif back=='task' and request.GET.get('task','').isdigit():back_url=reverse('planning:task_detail',args=[request.GET['task']]);back_label='К заданию'
    else:
        back_url=reverse('personnel:movement_reviews')+('?kind=departure' if row.kind!='ARRIVAL' else '')+'#movement-requests'
        back_label='К заявкам перевахты'
    referer=request.META.get('HTTP_REFERER','')
    if back=='' and '/planning/tasks/' in referer and referer.startswith(request.build_absolute_uri('/')):
        back_url=referer;back_label='К заданию'
    from .departure_workflow import active_route_roles,route_for
    route=route_for(row);own_route=route.get(user_role,{}).get('status') not in {None,'WAITING'}
    functional_access=(user_role=='PEREVAKHTA_SPECIALIST' and row.status in {'PEREVAKHTA','AT_HUB','EN_ROUTE'} or
        user_role=='PERSONNEL_SPECIALIST' and row.kind=='ARRIVAL' and row.employment_kind=='NEW' and row.status=='AT_HUB')
    allowed=(user_role in {'ADMIN','CEO','HR_HEAD','PEREVAKHTA_SPECIALIST'} or row.requested_by_id==request.user.pk or own_route or
        user_role in active_route_roles(row) or functional_access)
    if not allowed:raise PermissionDenied('Эта заявка не находится на вашем этапе и недоступна для просмотра.')
    if row.status=='OPEN' and row.approval_batch and hasattr(row,'recruitment_arrival'):
        if request.method=='POST':raise PermissionDenied('Строки пакетного черновика редактируются только общей формой.')
        return redirect('personnel:recruitment_arrival_bulk_edit',batch=row.approval_batch)
    workflow_action=request.POST.get('workflow_action') if request.method=='POST' else None
    if workflow_action:
        from .departure_workflow import arrive_camp,arrive_hub,leave_hub,receive_withholding_statements,register_new_employee,resubmit,update_hub
        try:
            if workflow_action=='resubmit':resubmit(request.user,row)
            elif workflow_action=='arrive_hub':arrive_hub(request.user,row,forms.DateField().clean(request.POST.get('hub_arrived_on')))
            elif workflow_action=='hub_documents':
                planned_arrival=forms.DateField().clean(request.POST.get('planned_hub_arrival_date')) if request.POST.get('planned_hub_arrival_date') else None
                ticket_cost=forms.DecimalField(required=False,min_value=0,max_digits=12,decimal_places=2).clean(request.POST.get('ticket_cost'))
                update_hub(request.user,row,tickets_ready=request.POST.get('tickets_ready')=='1',ticket_cost=ticket_cost,ticket_document=request.FILES.get('ticket_document'),
                    clearance_ready=request.POST.get('clearance_ready')=='1',clearance_document=request.FILES.get('clearance_document'),
                    planned_hub_arrival_date=planned_arrival)
            elif workflow_action=='leave_hub':leave_hub(request.user,row,forms.DateField().clean(request.POST.get('hub_departed_on')))
            elif workflow_action=='arrive_camp':
                from .arrival_assignment import prompt
                arrive_camp(request.user,row,forms.DateField().clean(request.POST.get('final_arrived_on')))
                row.refresh_from_db(fields=['event'])
                prompt(request, CampStay.objects.filter(company=request.user.company, events__pk=row.event_id))
            elif workflow_action=='withholding_received':receive_withholding_statements(request.user,row)
            elif workflow_action=='register_new_employee':
                registration=NewEmployeeRegistrationForm(request.POST,company=request.user.company)
                if not registration.is_valid():raise ValidationError('; '.join(error for errors in registration.errors.values() for error in errors))
                register_new_employee(request.user,row,**registration.cleaned_data)
            else:raise ValidationError('Неизвестное действие по заявке.')
        except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
        else:messages.success(request,{'resubmit':'Заявка повторно отправлена руководителю.','arrive_hub':'Прибытие в ОП Дудинка зафиксировано.','hub_documents':'Данные по билетам и обходному листу сохранены.','leave_hub':'Выезд из ОП Дудинка зафиксирован.','arrive_camp':'Фактический заезд в местонахождение подтверждён. Заявка завершена.','withholding_received':'Получение заявления на удержание подтверждено.','register_new_employee':'Сотрудник оформлен. Данные будут связаны с карточкой ЗУП при следующей синхронизации.'}[workflow_action])
        return redirect('personnel:movement_review_accept',pk=row.pk)
    from .departure_workflow import approval_task_key,is_dudinka_location,movement_location,travel_details_complete
    details_complete=travel_details_complete(row)
    dudinka_work_location=is_dudinka_location(movement_location(row))
    perevakhta_data_stage='PEREVAKHTA_SPECIALIST' in active_route_roles(row) and user_role in {'ADMIN','HR_HEAD','PEREVAKHTA_SPECIALIST'}
    if row.status=='CANCELLED' and request.method=='POST':
        messages.error(request,'Отменённую заявку нельзя редактировать.');return redirect('personnel:movement_review_accept',pk=row.pk)
    edit_mode=row.status!='CANCELLED' and (row.status in {'OPEN','RETURNED'} or row.status in {'PENDING_APPROVAL','PEREVAKHTA'} and not details_complete and user_role in {'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'} or request.GET.get('edit')=='1' or request.method=='POST')
    complete_details=request.method=='POST' and (request.POST.get('review_action')=='complete_details' or request.POST.get('review_action')=='save' and perevakhta_data_stage)
    if complete_details and user_role not in {'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'}:raise PermissionDenied('Данные поездки заполняет перевахта.')
    confirm=request.method=='POST' and request.POST.get('review_action')=='confirm'
    if confirm and row.status != 'OPEN':
        messages.info(request,'Заявка уже обработана. Проверьте текущий этап.')
        return redirect('personnel:movement_review_accept',pk=row.pk)
    form=MovementReviewForm(request.POST if request.method=='POST' else None,instance=row,confirm=confirm or complete_details)
    if request.method=='POST' and form.is_valid():
        try:
            locked,submit_draft,message = _save_movement_review(
                request.user,form,confirm=confirm,complete_details=complete_details)
        except ValidationError as exc:
            form.add_error(None, '; '.join(exc.messages))
            if confirm:
                _show_missing_approvers(form,request.user)
        except IntegrityError:
            PERFORMANCE.exception('Не удалось сохранить заявку перевахты %s',row.pk)
            form.add_error(None,'Заявка не сохранена. Проверьте её состояние в журнале перед повторной отправкой.')
        else:
            messages.success(request,message)
            if complete_details:
                from apps.planning.models import WorkTask
                task=WorkTask.objects.filter(company=request.user.company,key=approval_task_key(locked)).first()
                if task:return redirect('planning:task_detail',pk=task.pk)
                return redirect('personnel:movement_review_accept',pk=row.pk)
            if row.status=='ACCEPTED' and not confirm:return redirect('personnel:movement_review_accept',pk=row.pk)
            if submit_draft and locked.requested_by_id==request.user.pk:return redirect('personnel:my_movement_requests')
            return redirect(back_url)
    from .models import CampObjectLink
    from apps.projects.models import ConstructionObject
    tree={obj.pk:obj.parent_id for obj in ConstructionObject.objects.filter(company=request.user.company)};pairs={}
    for object_id,camp_id in CampObjectLink.objects.filter(company=request.user.company,camp__is_active=True).values_list('construction_object_id','camp_id'):
        current=object_id;seen=set()
        while current and current not in seen:
            seen.add(current);pairs.setdefault(str(current),set()).add(camp_id);current=tree.get(current)
    can_cancel_request=user_role in {'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'} and not (user_role=='PERSONNEL_DISPATCHER' and row.has_approved_stage()) and row.status not in {'AT_HUB','EN_ROUTE','COMPLETED','CANCELLED'} and not row.event_id and not row.hub_arrived_on
    can_restore_request=user_role=='ADMIN' and row.status=='CANCELLED' and not row.pool_candidate_id and not row.event_id and not row.hub_arrived_on and not row.hub_departed_on and not row.final_arrived_on
    can_delete_request=user_role=='ADMIN' and row.status=='CANCELLED' and not row.event_id and not row.hub_arrived_on and not row.hub_departed_on and not row.final_arrived_on
    can_manage_workflow=(user_role in {'ADMIN','HR_HEAD','PEREVAKHTA_SPECIALIST'} or
        user_role=='PERSONNEL_DISPATCHER' and row.kind=='ARRIVAL' and row.status=='EN_ROUTE') and not (row.status=='PEREVAKHTA' and not details_complete)
    needs_zup_registration=row.kind=='ARRIVAL' and row.employment_kind=='NEW' and row.status=='AT_HUB' and not row.person.employee_id
    registration_form=NewEmployeeRegistrationForm(company=request.user.company,initial={'phone':row.phone}) if needs_zup_registration else None
    can_register_employee=needs_zup_registration and user_role in {'ADMIN','HR_HEAD','PERSONNEL_SPECIALIST','PEREVAKHTA_SPECIALIST'}
    from .departure_workflow import withholding_identity
    pending_withholding_requests=MovementReviewRequest.objects.filter(withholding_identity(row),company=request.user.company,
        status='CANCELLED',withholding_statement_required=True,withholding_statement_received_at__isnull=True).exclude(pk=row.pk).order_by('-cancelled_at','-pk')
    can_receive_withholding=user_role in {'ADMIN','HR_HEAD','PEREVAKHTA_SPECIALIST','PERSONNEL_SPECIALIST'}
    from .departure_workflow import route_summary
    from apps.accounts.approval_routes import route_block
    return render(request,'personnel/movement_review.html',{'row':row,'form':form,'edit_mode':edit_mode,'perevakhta_data_stage':perevakhta_data_stage,'travel_details_complete':details_complete,'approval_route_steps':route_summary(row),'workflow_today':timezone.localdate(),'can_manage_workflow':can_manage_workflow,'can_cancel_request':can_cancel_request,'can_restore_request':can_restore_request,'can_delete_request':can_delete_request,
        'needs_zup_registration':needs_zup_registration,'can_register_employee':can_register_employee,'registration_form':registration_form,
        'pending_withholding_requests':pending_withholding_requests,'can_receive_withholding':can_receive_withholding,
        'personnel_section':'reviews','project_camps':{key:sorted(value) for key,value in pairs.items()},'dudinka_work_location':dudinka_work_location,
        'movement_cancellation_kinds':MovementReviewRequest.CANCELLATION_KINDS,
        'back_url':back_url,'back_label':back_label,
        'unified_approval':route_block(row,'MOVEMENT',request.user)})


@login_required
def movement_review_ticket(request,pk):
    """Download through Django because the Windows application server does not expose /media/."""
    from pathlib import Path
    from core.permissions import require_roles,role_code
    require_roles(request.user,{'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','MANAGER','PEREVAKHTA_SPECIALIST'})
    rows=MovementReviewRequest.objects.filter(pk=pk,company=request.user.company).exclude(ticket_document='')
    if role_code(request.user)=='PERSONNEL_DISPATCHER':rows=rows.filter(requested_by=request.user)
    row=get_object_or_404(rows)
    try:stream=row.ticket_document.storage.open(row.ticket_document.name,'rb')
    except (FileNotFoundError,OSError):raise Http404('Файл билета не найден в хранилище.')
    return FileResponse(stream,as_attachment=True,filename=Path(row.ticket_document.name).name,content_type='application/octet-stream')


@login_required
def movement_review_clearance(request,pk):
    """Download through Django because the Windows application server does not expose /media/."""
    from pathlib import Path
    from core.permissions import require_roles,role_code
    require_roles(request.user,{'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','MANAGER','PEREVAKHTA_SPECIALIST'})
    rows=MovementReviewRequest.objects.filter(pk=pk,company=request.user.company).exclude(clearance_document='')
    if role_code(request.user)=='PERSONNEL_DISPATCHER':rows=rows.filter(requested_by=request.user)
    row=get_object_or_404(rows)
    try:stream=row.clearance_document.storage.open(row.clearance_document.name,'rb')
    except (FileNotFoundError,OSError):raise Http404('Файл обходного листа не найден в хранилище.')
    return FileResponse(stream,as_attachment=True,filename=Path(row.clearance_document.name).name,content_type='application/octet-stream')


@login_required
@require_http_methods(['POST'])
def movement_review_cancel(request,pk):
    from .departure_workflow import cancel_request
    query=MovementReviewRequest.objects.filter(company=request.user.company)
    from core.permissions import role_code
    if role_code(request.user)=='PERSONNEL_DISPATCHER':query=query.filter(requested_by=request.user)
    row=get_object_or_404(query,pk=pk)
    try:cancel_request(request.user,row,request.POST.get('reason',''),request.POST.get('cancellation_kind') or 'OTHER')
    except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
    else:messages.success(request,'Заявка отменена и сохранена в истории.')
    return redirect(request.POST.get('next') or reverse('personnel:movement_review_accept',args=[pk]))


@login_required
@require_http_methods(['POST'])
def movement_review_restore(request,pk):
    from .departure_workflow import restore_cancelled_request
    row=get_object_or_404(MovementReviewRequest,company=request.user.company,pk=pk)
    try:restore_cancelled_request(request.user,row,request.POST.get('comment',''))
    except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
    else:messages.success(request,'Заявка восстановлена на этап, который был до отмены.')
    return redirect(request.POST.get('next') or reverse('personnel:movement_review_accept',args=[pk]))


@login_required
@require_http_methods(['POST'])
def movement_review_delete(request,pk):
    from .departure_workflow import delete_request
    from core.permissions import role_code
    query=MovementReviewRequest.objects.filter(company=request.user.company)
    if role_code(request.user)=='PERSONNEL_DISPATCHER':query=query.filter(requested_by=request.user)
    row=get_object_or_404(query,pk=pk)
    try:delete_request(request.user,row)
    except ValidationError as exc:
        messages.error(request,'; '.join(exc.messages));return redirect('personnel:movement_review_accept',pk=pk)
    messages.success(request,'Отменённая заявка удалена безвозвратно.')
    return redirect(reverse('personnel:movement_reviews')+'#movement-requests')



@login_required
def history(request,pk):
    person=get_object_or_404(scoped(request,Person),pk=pk)
    stays=person.stays.select_related('camp','recorded_by','cancelled_by')
    for stay in stays:stay.can_cancel=can_edit_fact_day(request.user,stay.arrived_on)
    events=person.housing_events.select_related('from_camp','to_camp','recorded_by')
    from .plan_assignments import assignment_history
    return render(request,'personnel/housing_history.html',{'person':person,'stays':stays,'events':events,'assignments':assignment_history(person)})


@login_required
@require_http_methods(['GET','POST'])
def cancel(request,pk):
    stay=get_object_or_404(scoped(request,CampStay).select_related('person','camp'),pk=pk)
    try:require_fact_day(request.user,stay.arrived_on)
    except ValidationError as exc:raise PermissionDenied('; '.join(exc.messages))
    class CancelForm(forms.Form):
        reason=forms.CharField(label='Причина отмены',max_length=500,widget=forms.Textarea(attrs={'class':'form-control','rows':3}))
        version=forms.CharField(widget=forms.HiddenInput)
    form=CancelForm(request.POST if request.method=='POST' else None,initial={'version':stay.updated_at.isoformat()})
    if request.method=='POST' and form.is_valid():
        try:housing.cancel_stay(request.user,stay,form.cleaned_data['reason'],form.cleaned_data['version'])
        except ValidationError as exc:form.add_error(None,'; '.join(exc.messages))
        else:messages.success(request,'Размещение отменено. История сохранена.');return redirect('personnel:housing_history',pk=stay.person_id)
    return render(request,'personnel/form.html',{'form':form,'title':f'Отменить размещение: {stay}'})


@login_required
@require_http_methods(['GET','POST'])
def schedule(request,pk):
    person=get_object_or_404(scoped(request,Person).select_related('employee__position','schedule_slot'),pk=pk)
    from core.permissions import role_code
    manual_allowed=role_code(request.user)=='ADMIN'
    request_mode=request.method=='POST' and request.POST.get('schedule_action')=='request_zup'
    if request.method=='POST' and not request_mode and not manual_allowed:raise PermissionDenied('График сотрудника меняется через заявку в ЗУП.')
    request_form=ZupScheduleChangeForm(request.POST if request_mode else None,person=person)
    form=PersonScheduleForm(request.POST if request.method=='POST' and not request_mode else None,person=person)
    if request_mode and request_form.is_valid():
        from .schedule_changes import request_change
        try:request_change(request.user,person,request_form.cleaned_data['schedule'])
        except ValidationError as exc:request_form.add_error(None,'; '.join(exc.messages))
        else:
            messages.success(request,'Заявка создана. График изменится после подтверждения изменения очередной синхронизацией из ЗУП.')
            current=housing.present_stays(person.company,timezone.localdate()).filter(person=person).select_related('camp').first()
            camp_id=current.camp_id if current else person.schedule_slot.housing_camp_id if person.schedule_slot_id else None
            params={}
            if camp_id:params['camp']=camp_id
            params['q']=person.display_name
            return redirect(reverse('personnel:housing')+'?'+urlencode(params)+'#roster')
    if request.method=='GET' and request.GET.get('slot','').isdigit():
        selected=person.assignments.filter(company=person.company,pk=request.GET['slot'],cancelled_at=None).first()
        if selected:form.initial.update(slot=selected.pk,pattern=selected.pattern_id)
    if request.method=='POST' and not request_mode and form.is_valid():
        with transaction.atomic():
            from apps.accounts.models import Company
            from django.db.models import F
            Company.objects.filter(pk=request.user.company_id).update(name=F('name'))
            person=Person.objects.select_for_update().get(pk=person.pk,company=request.user.company)
            slot=form.cleaned_data.get('slot');pattern=form.cleaned_data.get('pattern')
            if slot:
                slot=StaffingSlot.objects.select_for_update().get(pk=slot.pk,person=person,company=person.company)
                if slot.cancelled_at:form.add_error('slot','Привязка удалена. Обновите страницу графика.')
                if pattern and pattern.board_id!=slot.group.board_id:
                    form.add_error('pattern','График должен принадлежать таблице выбранной строки. Выберите другую строку или очистите выбор строки.')
            if not form.errors:
                try:housing.check_schedule(person,form.cleaned_data['version'],slot)
                except ValidationError as exc:form.add_error(None,'; '.join(exc.messages))
            if not form.errors:
                if slot and slot.group.board.import_digest:
                    # Personal changes must not rewrite the imported opening balance.
                    from .models import ShiftPattern
                    board=Board.objects.filter(company=person.company,name='Графики сотрудников по местонахождениям',import_digest='').order_by('pk').first()
                    if board is None:board=Board.objects.create(company=person.company,name='Графики сотрудников по местонахождениям')
                    position=str(person.employee.position) if person.employee_id and person.employee.position_id else slot.group.position
                    group=board.groups.filter(position=position).first() or StaffingGroup.objects.create(company=person.company,board=board,position=position)
                    original=slot
                    if pattern and not form.cleaned_data.get('on_days'):pattern=ShiftPattern.objects.create(company=person.company,board=board,name=pattern.name,kind=pattern.kind,calendar=pattern.calendar,on_days=pattern.on_days,off_days=pattern.off_days,cycle_codes=pattern.cycle_codes)
                    slot=StaffingSlot(company=person.company,group=group,person=person,housing_camp=original.housing_camp,camp=original.camp,status=original.status,arrival_date=original.arrival_date,departure_date=original.departure_date,calendar=dict(original.calendar),comment='Личный график; начальные данные сохранены в исходной таблице.')
                if not slot:
                    board=pattern.board if pattern else Board.objects.filter(company=person.company,name='Графики сотрудников по местонахождениям',import_digest='').order_by('pk').first()
                    if board is None:board=Board.objects.create(company=person.company,name='Графики сотрудников по местонахождениям')
                    position=str(person.employee.position) if person.employee_id and person.employee.position_id else 'Без должности'
                    group=board.groups.filter(position=position).first() or StaffingGroup.objects.create(company=person.company,board=board,position=position)
                    slot=StaffingSlot(company=person.company,group=group,person=person)
                if form.cleaned_data.get('on_days'):
                    from .models import ShiftPattern
                    from .rotation_calendar import cycle_definition,work
                    from collections import Counter
                    cycle=cycle_definition(pattern)
                    codes=cycle['codes'] if cycle else list(pattern.calendar.values()) if pattern else []
                    defaults=Counter(str(code) for code in codes if work(code)).most_common(1)
                    hours=str(form.cleaned_data['hours']) if form.cleaned_data.get('hours') is not None else defaults[0][0] if defaults else 'МВ'
                    on,off=form.cleaned_data['on_days'],form.cleaned_data['off_days']
                    pattern=ShiftPattern.objects.create(company=person.company,board=slot.group.board,name=f'Индивидуальный ({on}/{off})',kind=pattern.kind if pattern else '',on_days=on,off_days=off,cycle_codes=[hours]*on+['МО']*off)
                slot.pattern=pattern
                start,end=form.cleaned_data.get('start'),form.cleaned_data.get('end')
                if start:
                    calendar=dict(slot.calendar);code=form.cleaned_data.get('code','');d=start
                    while d<=end:
                        if code:calendar[d.isoformat()]=code
                        else:calendar.pop(d.isoformat(),None)
                        d+=timedelta(days=1)
                    slot.calendar=calendar
                slot.save();person.schedule_slot=slot;person.save(update_fields=['schedule_slot','updated_at'])
                messages.success(request,'График сотрудника сохранён. Размещение по местонахождению не изменено.');return redirect('personnel:housing_history',pk=person.pk)
    pending=person.schedule_change_requests.filter(status='PENDING').select_related('requested_schedule','requested_by').first()
    return render(request,'personnel/person_schedule.html',{'form':form,'request_form':request_form,'person':person,'pending_schedule_change':pending,'manual_allowed':manual_allowed,'title':'График: '+person.display_name})


@login_required
@require_http_methods(['POST'])
def link_people(request):
    access(request);count=housing.link_people(request.user.company)
    messages.success(request,f'Связано карточек: {count}. Неоднозначные совпадения оставлены для ручного уточнения.');return redirect('personnel:people')


def workbook_response(filename,title,rows):
    from openpyxl import Workbook
    from openpyxl.styles import Font,PatternFill
    book=Workbook();sheet=book.active;sheet.title=title
    def cell_value(value):
        if isinstance(value,datetime) and timezone.is_aware(value):
            value=timezone.localtime(value).replace(tzinfo=None)
        return "'"+value if isinstance(value,str) and value.startswith(('=','+','-','@')) else value
    for row in rows:sheet.append([cell_value(value) for value in row])
    sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
    for cell in sheet[1]:cell.font=Font(bold=True,color='FFFFFF');cell.fill=PatternFill('solid',fgColor='167A94')
    for col in sheet.columns:sheet.column_dimensions[col[0].column_letter].width=26
    stream=BytesIO();book.save(stream);response=HttpResponse(stream.getvalue(),content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet');response['Content-Disposition']=f'attachment; filename="{filename}"';return response


@login_required
def roster_export(request):
    from .rotation import RotationFilter,filter_position,filter_rotation_rows,normalize_rotation_filter_data,rotation_rows,rotation_stats,status_indicator
    raw=request.GET.copy();raw['date']=str(timezone.localdate());raw=normalize_rotation_filter_data(raw,request.user.company)
    selector=RotationFilter(raw,company=request.user.company)
    if not selector.is_valid():raise Http404('Некорректные фильтры перевахты.')
    camps=list(selector.selected_camps(request.user.company));data=selector.cleaned_data;day=data['date']
    base_rows,days,_=rotation_rows(request.user.company,camps,day,construction_object=data.get('construction_object'),include_unassigned=not data.get('construction_object') and not data.get('camps'))
    rows=filter_position(filter_rotation_rows(base_rows,query=data.get('q',''),state=data.get('state','')),data.get('position'))
    stats=rotation_stats(rows)
    if data.get('state'):
        summary_rows=filter_position(filter_rotation_rows(base_rows,query=data.get('q','')),data.get('position'))
        summary_stats=rotation_stats(summary_rows)
    else:summary_rows=rows;summary_stats=stats.copy()
    departing=filter_position(filter_rotation_rows(base_rows,query=data.get('q',''),state='DEPARTING'),data.get('position'))
    summary_stats['departing']=len(departing)
    for row in rows:row['status_tone'],row['status_caption'],row['status_help']=status_indicator(row)
    from .housing_plan import monthly_plan,position_headers,summary_metrics
    plan_context=monthly_plan(request.user,camps[0],day,camps=camps,construction_object=data.get('construction_object'))
    groups=position_headers(request.user.company,rows,plan_context,query=data.get('q',''),position=data.get('position'),state=data.get('state',''))
    summary_groups=groups if not data.get('state') else position_headers(request.user.company,summary_rows,plan_context,query=data.get('q',''),position=data.get('position'))
    normalized=lambda value:' '.join(str(value).split()).casefold()
    summaries={normalized(group['name']):group['summary'] for group in summary_groups}
    for group in groups:group['summary']=summaries.get(normalized(group['name']),group['summary'])
    summary=summary_metrics(summary_stats,summary_groups,plan_context['housing_plan_months'])
    # The detailed calendar in the workbook starts on the export date and uses
    # the same forecast boundary as the dispatcher calendar on the portal.
    calendar_end=date(day.year+1,12,31)
    schedule_dates=[day+timedelta(days=offset) for offset in range((calendar_end-day).days+1)]
    from .rotation_calendar import stays_by_person
    person_ids=[row['person'].pk for row in rows if row.get('person')]
    history=stays_by_person(request.user.company,person_ids)
    for row in rows:
        person=row.get('person')
        values_calendar=calendar_for(
            row.get('schedule_slot') or row.get('slot'),person=person,
            start=day,end=calendar_end,stays=history.get(person.pk,[]) if person else [],
        )
        row['export_calendar_codes']=[values_calendar.get(str(current),'') for current in schedule_dates]
    state_labels=dict(selector.fields['state'].choices)
    filters={**data,'state_label':state_labels.get(data.get('state',''),''),'roster_view':'groups' if raw.get('roster_view')=='groups' else 'positions'}
    from .rotation_export import build_rotation_workbook
    content=build_rotation_workbook(day=day,rows=rows,days=days,schedule_dates=schedule_dates,groups=groups,summary=summary,summary_stats=summary_stats,selected_camps=camps,filters=filters)
    response=HttpResponse(content,content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition']=f'attachment; filename="personnel_dispatcher_{day:%Y-%m-%d}.xlsx"'
    return response



@login_required
@require_http_methods(['GET'])
def individual_calendar(request,pk):
    from datetime import timedelta
    from django.http import JsonResponse
    from .services import is_work
    person=get_object_or_404(scoped(request,Person).select_related('employee','schedule_slot'),pk=pk)
    raw=request.GET.get('month',timezone.localdate().strftime('%Y-%m'))
    try:month=date.fromisoformat(raw+'-01')
    except ValueError:return JsonResponse({'error':'Укажите месяц в формате ГГГГ-ММ.'},status=400)
    slot=housing.schedule_slot(person);calendar=calendar_for(slot,person=person,start=month,end=month+timedelta(days=730))
    last=monthrange(month.year,month.month)[1]
    days=[month.replace(day=n) for n in range(1,last+1)]
    previous=(month-timedelta(days=1)).replace(day=1);following=(month+timedelta(days=32)).replace(day=1)
    from .rotation_calendar import description,schedule_label
    return JsonResponse({'name':person.display_name,'number':person.display_employee_number,'month':month.strftime('%Y-%m'),
        'schedule_info':description(slot,min(max(timezone.localdate(),month),days[-1]),person=person),
        'pattern':schedule_label(slot,person),
        'offset':month.weekday(),'previous':previous.strftime('%Y-%m'),'next':following.strftime('%Y-%m'),
        'edit_url':reverse('personnel:person_schedule',args=[person.pk]),
        'days':[{'day':d.day,'date':str(d),'code':calendar.get(str(d),''),'work':is_work(calendar.get(str(d),'')),'today':d==timezone.localdate()} for d in days]})


def movement_context(request):
    from .models import ArrivalPreparation
    from django.core.paginator import Paginator
    rows=ArrivalPreparation.objects.filter(company=request.user.company,candidate__request__cancelled_at__isnull=True,status__in=['EXPECTED','ARRIVED']).filter(Q(actual_stay__isnull=True)|Q(actual_stay__cancelled_at__isnull=False)).select_related('candidate__request__construction_object','camp','employee','actual_stay').order_by('expected_on','pk')
    recruitment_data=recruitment_dispatch_data(request.user.company)
    return {'personnel_section':'movements','arrival_queue':Paginator(rows,25).get_page(request.GET.get('arrivals_page')),
        'new_employee_recommendation_count':len(recruitment_data['new_arrival_recommendations'])}


def dispatcher_filter_context(request):
    """Common project, camp, employee and position filters for dispatcher lists."""
    from apps.projects.models import ConstructionObject
    from apps.resources.models import Position
    project_value=request.GET.get('project','').strip()
    position_value=request.GET.get('position','').strip()
    camp_values=request.GET.getlist('camp')
    project=ConstructionObject.objects.filter(company=request.user.company,pk=project_value).first() if project_value.isdigit() else None
    position=Position.objects.filter(company=request.user.company,pk=position_value).first() if position_value.isdigit() else None
    camps=list(Camp.objects.filter(company=request.user.company,pk__in=[value for value in camp_values if value.isdigit()]).order_by('name','pk'))
    query=' '.join(request.GET.get('q','').split())
    project_ids=[]
    if project:
        project_ids=[project.pk]
        pairs=list(ConstructionObject.objects.filter(company=request.user.company,project=project.project).values_list('pk','parent_id'))
        while True:
            children=[pk for pk,parent_id in pairs if parent_id in project_ids and pk not in project_ids]
            if not children:break
            project_ids.extend(children)
    selected_camp_ids=[camp.pk for camp in camps]
    return {
        'dispatcher_filter_query':query,'dispatcher_filter_project':project,'dispatcher_filter_project_ids':project_ids,
        'dispatcher_filter_position':position,'dispatcher_filter_camps':camps,'dispatcher_filter_camp_ids':selected_camp_ids,
        'dispatcher_project_options':ConstructionObject.objects.filter(company=request.user.company).select_related('project').order_by('project__name','name','pk'),
        'dispatcher_camp_options':Camp.objects.filter(company=request.user.company,is_active=True).order_by('name','pk'),
        'dispatcher_position_options':Position.objects.filter(company=request.user.company).order_by('name','pk'),
    }


def filter_recommendations(recommendations,query='',position=None):
    """Apply the employee and directory-position part of dispatcher filters."""
    terms=query.casefold().split()
    result={}
    for kind,rows in recommendations.items():
        filtered=[]
        for row in rows:
            person=row['person'];employee=row.get('employee')
            haystack=' '.join(filter(None,[person.display_name,person.display_employee_number,getattr(employee,'phone','')])).casefold()
            if terms and not all(term in haystack for term in terms):continue
            if position and (not employee or employee.position_id!=position.pk):continue
            filtered.append(row)
        result[kind]=filtered
    return result


def movement_recommendation_counts(company):
    """Company-wide counters shown consistently in the dispatcher navigation."""
    from .movement_recommendations import build
    recommendations=build(company,timezone.localdate())
    return {'arrival_recommendation_count':len(recommendations['ARRIVAL']),
        'departure_recommendation_count':len(recommendations['DEPARTURE'])}


def recruitment_dispatch_data(company):
    from django.db.models import Prefetch
    from .models import RecruitmentRequest,RecruitmentCandidate
    candidates=RecruitmentCandidate.objects.select_related('request__construction_object','request__position_ref','pool_candidate__camp','arrival__movement_request','arrival__camp').order_by('created_at','pk')
    requests=list(RecruitmentRequest.objects.filter(company=company,cancelled_at__isnull=True,completed_at__isnull=True).filter(
        Q(closed_at__isnull=True)|Q(close_kind='AUTO')).select_related(
        'construction_object','assigned_to').prefetch_related(Prefetch('candidates',queryset=candidates)).order_by('required_on','pk'))
    for row in requests:
        row.arrival_started_count=sum(1 for candidate in row.candidates.all()
            if getattr(candidate,'arrival',None) and candidate.arrival.status!='CANCELLED')
    recommendations=[candidate for row in requests for candidate in row.candidates.all()
        if candidate.can_handoff and not getattr(getattr(candidate,'arrival',None),'movement_request_id',None)]
    return {'recruitment_requests':requests,'new_arrival_recommendations':recommendations,
        'new_employee_recommendation_count':len(recommendations)}


@login_required
@require_http_methods(['GET','POST'])
def movements(request):
    return workspace(request,movements=True,movement_page='new')


@login_required
@require_http_methods(['GET'])
def new_employee_arrivals(request):
    movement_access(request)
    from core.permissions import role_code
    from . import recruitment as recruitment_service
    role=role_code(request.user);filters=dispatcher_filter_context(request)
    data=recruitment_dispatch_data(request.user.company)
    recommendations=[];terms=filters['dispatcher_filter_query'].casefold().split()
    for candidate in data['new_arrival_recommendations']:
        request_row=candidate.request;pool=candidate.pool_candidate
        arrival=getattr(candidate,'arrival',None)
        camp_id=(pool.camp_id if pool and pool.camp_id else arrival.camp_id if arrival else None)
        if filters['dispatcher_filter_project_ids'] and request_row.construction_object_id not in filters['dispatcher_filter_project_ids']:continue
        if filters['dispatcher_filter_camp_ids'] and camp_id not in filters['dispatcher_filter_camp_ids']:continue
        if filters['dispatcher_filter_position'] and not (request_row.position_ref_id==filters['dispatcher_filter_position'].pk or request_row.position.strip().casefold()==filters['dispatcher_filter_position'].name.strip().casefold()):continue
        haystack=f'{candidate.full_name} {candidate.phone}'.casefold()
        if terms and not all(term in haystack for term in terms):continue
        recommendations.append(candidate)
    data['new_arrival_recommendations']=recommendations;data['new_employee_recommendation_count']=len(recommendations)
    return render(request,'personnel/new_employee_arrivals.html',{
        'personnel_section':'movements','dispatcher_page':'new_employees','can_dispatch':role in recruitment_service.DISPATCH,
        'can_recruit':role in recruitment_service.RECRUIT,**movement_recommendation_counts(request.user.company),
        **data,**filters})


@login_required
def my_movement_requests(request):
    from core.permissions import require_roles,role_code
    require_roles(request.user,{'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'})
    request_role=role_code(request.user)
    from collections import OrderedDict
    from django.db.models import Prefetch
    from django.core.paginator import Paginator
    from .models import MovementReviewEvent
    scope=request.GET.get('scope','active');scope=scope if scope in {'active','history','all'} else 'active'
    kind=request.GET.get('kind','');kind=kind if kind in {'ARRIVAL','DEPARTURE','TRANSFER'} else ''
    stage_choices=[('ACTION_REQUIRED','Требует моего действия'),('APPROVAL','Согласование'),('PROCESSING','Обработка перевахтой'),('TICKETS','Покупка билетов'),
        ('DUDINKA_ARRIVAL','Ожидается прибытие в ОП Дудинка'),('DUDINKA','В ОП Дудинка'),('EN_ROUTE','В пути'),
        ('COMPLETED','Завершено'),('CANCELLED','Отменено')]
    stage=request.GET.get('stage','');stage=stage if stage in dict(stage_choices) else ''
    filters=dispatcher_filter_context(request)
    query=MovementReviewRequest.objects.filter(company=request.user.company,requested_by=request.user)
    terminal={'COMPLETED','CANCELLED','ACCEPTED'}
    if scope=='active':query=query.exclude(status__in=terminal)
    elif scope=='history':query=query.filter(status__in=terminal)
    if kind:query=query.filter(kind=kind)
    search=filters['dispatcher_filter_query']
    if search:query=query.filter(Q(person__full_name__icontains=search)|Q(request_number__icontains=search)|Q(base_city__icontains=search))
    if filters['dispatcher_filter_project_ids']:
        query=query.filter(Q(construction_object_id__in=filters['dispatcher_filter_project_ids'])|Q(site_object_id__in=filters['dispatcher_filter_project_ids']))
    if filters['dispatcher_filter_camp_ids']:
        query=query.filter(Q(to_camp_id__in=filters['dispatcher_filter_camp_ids'])|Q(from_camp_id__in=filters['dispatcher_filter_camp_ids']))
    if filters['dispatcher_filter_position']:
        position_name=filters['dispatcher_filter_position'].name
        query=query.filter(Q(planning_position_name__iexact=position_name)|Q(position_name__iexact=position_name))
    stage_filters={
        'ACTION_REQUIRED':Q(status__in=['OPEN','RETURNED'])|Q(status='EN_ROUTE',kind='ARRIVAL'),
        'APPROVAL':Q(status='PENDING_APPROVAL'),'PROCESSING':Q(status='OPEN'),
        'TICKETS':Q(status='PEREVAKHTA',kind='ARRIVAL',tickets_ready=False),
        'DUDINKA_ARRIVAL':Q(status='PEREVAKHTA')&~Q(kind='ARRIVAL',tickets_ready=False),
        'DUDINKA':Q(status='AT_HUB'),'EN_ROUTE':Q(status='EN_ROUTE'),
        'COMPLETED':Q(status__in=['COMPLETED','ACCEPTED']),'CANCELLED':Q(status='CANCELLED'),
    }
    if stage:query=query.filter(stage_filters[stage])
    query=query.select_related('person__employee','from_camp','to_camp','approved_by').order_by('-created_at','-pk')
    if scope=='history':
        history_page=Paginator(query,50).get_page(request.GET.get('page'))
        page_ids=[row.pk for row in history_page.object_list]
        events_by_request={}
        for event in MovementReviewEvent.objects.filter(request_id__in=page_ids).select_related('actor').order_by('created_at','pk'):
            events_by_request.setdefault(event.request_id,[]).append(event)
        for row in history_page.object_list:row.page_events=events_by_request.get(row.pk,[])
        rows_for_groups=[]
    else:
        rows_for_groups=list(query.prefetch_related(Prefetch('workflow_events',queryset=MovementReviewEvent.objects.select_related('actor'))))
        history_page=None
    grouped=OrderedDict();filtered_rows=[]
    for row in rows_for_groups:
        row.can_cancel=request_role in {'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'} and not row.has_approved_stage() and row.status not in {'AT_HUB','EN_ROUTE','COMPLETED','CANCELLED'} and not row.event_id and not row.hub_arrived_on
        row.can_delete=False
        filtered_rows.append(row)
        key=str(row.approval_batch) if row.approval_batch else f'row-{row.pk}'
        group=grouped.setdefault(key,{'key':key,'is_batch':bool(row.approval_batch),'created_at':row.created_at,'kind':row.kind,'kind_label':row.get_kind_display(),'items':[]})
        group['items'].append(row)
    for group in grouped.values():
        statuses={row.status for row in group['items']}
        group['is_draft']=group['is_batch'] and group['kind']=='ARRIVAL' and statuses=={'OPEN'}
        if group['is_draft']:group['status']='Черновик';group['status_class']='bg-secondary'
        elif 'RETURNED' in statuses:group['status']='Требует доработки';group['status_class']='bg-danger'
        elif 'PENDING_APPROVAL' in statuses:group['status']='На согласовании';group['status_class']='bg-warning text-dark'
        elif statuses <= {'COMPLETED','ACCEPTED'}:group['status']='Завершено';group['status_class']='bg-success'
        elif statuses == {'CANCELLED'}:group['status']='Отменено';group['status_class']='bg-secondary'
        else:group['status']='В работе';group['status_class']='bg-info text-dark'
    active_count=MovementReviewRequest.objects.filter(company=request.user.company,requested_by=request.user).exclude(status__in=terminal).count()
    filter_pairs=[]
    if search:filter_pairs.append(('q',search))
    if filters['dispatcher_filter_project']:filter_pairs.append(('project',filters['dispatcher_filter_project'].pk))
    filter_pairs.extend(('camp',pk) for pk in filters['dispatcher_filter_camp_ids'])
    if filters['dispatcher_filter_position']:filter_pairs.append(('position',filters['dispatcher_filter_position'].pk))
    if kind:filter_pairs.append(('kind',kind))
    if stage:filter_pairs.append(('stage',stage))
    return render(request,'personnel/my_movement_requests.html',{'personnel_section':'movements','dispatcher_page':'requests',**movement_recommendation_counts(request.user.company),'groups':list(grouped.values()),'scope':scope,'kind':kind,
        'stage':stage,'stage_choices':stage_choices,'query':search,'movement_filter_query':urlencode(filter_pairs),'active_request_count':active_count,'history_page':history_page,
        'movement_cancellation_kinds':MovementReviewRequest.CANCELLATION_KINDS,**filters})


@login_required
@require_http_methods(['GET','POST'])
def arrivals(request):
    return workspace(request,movements=True,movement_page='arrival')


@login_required
@require_http_methods(['GET','POST'])
def departures(request):
    return workspace(request,movements=True,movement_page='departure')
