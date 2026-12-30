"""Actual camp residence and its dated movement history."""

from core.fact_history import with_history_actor
from core.fact_edit_window import require_fact_day
from datetime import date, timedelta
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction, IntegrityError
from django.db.models import Q, F, Count, Max
from django.utils import timezone
from apps.resources.models import Employee
from .models import Camp, CampObjectLink, CampStay, HousingEvent, MovementReviewRequest, Person, StaffingSlot, Board, StaffingGroup

SALT='personnel-camp-movement-v1'
MOVEMENT_BACKDATE_DAYS=90


def can_edit_movement_day(user,day,*,today=None):
    """Movement-specific window: personnel dispatchers may backdate 90 days."""
    today=today or timezone.localdate()
    if day is None or day>today:return False
    from core.permissions import role_code
    if role_code(user) in {'ADMIN','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'}:
        return day>=today-timedelta(days=MOVEMENT_BACKDATE_DAYS) or role_code(user)=='ADMIN'
    from core.fact_edit_window import can_edit_fact_day
    return can_edit_fact_day(user,day,today=today)


def require_movement_day(user,day):
    if can_edit_movement_day(user,day):return
    today=timezone.localdate()
    if day and day>today:raise ValidationError('Будущее фактическое перемещение сохранить нельзя.')
    raise ValidationError(f'Обычный диспетчер может оформить перемещение не более чем за {MOVEMENT_BACKDATE_DAYS} дней назад.')


def can_setup_direct_movement(user):
    """Allow the real administrator to test facts while acting as a portal role."""
    from core.permissions import role_code
    if role_code(user) in {'ADMIN','PERSONNEL_DISPATCHER'}:return True
    from core.impersonation import context as acting_context
    acting=acting_context.get();actor=acting.get('actor') if acting else None
    return bool(actor and actor.company_id==user.company_id and role_code(actor)=='ADMIN')


def movement_window_context(user,day):
    today=timezone.localdate();editable=can_edit_movement_day(user,day,today=today)
    if day>today:message='Будущая дата доступна только для просмотра факта. Плановую заявку на заезд, выезд или перевод создать можно.'
    elif editable:
        message=(f'Фактические перемещения доступны за последние {MOVEMENT_BACKDATE_DAYS} дней. '
                 'Для даты старше вчерашней укажите комментарий-основание.')
    else:message=f'Дата старше {MOVEMENT_BACKDATE_DAYS} дней. Доступен только просмотр.'
    return {'fact_day_editable':editable,'movement_form_editable':editable or day>today,
        'fact_edit_deadline':today,'fact_window_message':message}


def require_backdate_comment(day,comment):
    # Yesterday remains inside the ordinary correction window. A reason is
    # mandatory when the dispatcher uses the extended historical window.
    if day<timezone.localdate()-timedelta(days=1) and not comment.strip():
        raise ValidationError('Для перемещения задним числом укажите комментарий-основание.')


def present_stays(company, day):
    return CampStay.objects.filter(company=company,cancelled_at=None,arrived_on__lte=day).filter(Q(departed_on=None)|Q(departed_on__gt=day))


def available_employee_ids(obj,day):
    return present_stays(obj.company,day).filter(camp__company=obj.company,camp__object_links__company=obj.company,
        camp__object_links__construction_object=obj,person__company=obj.company,person__employee__company=obj.company,
        person__employee__is_active=True).exclude(person__employee=None).values('person__employee_id')


def require_available(employee,obj,day,lock=False):
    if lock:
        camp_ids=present_stays(obj.company,day).filter(person__employee=employee).values('camp_id')
        list(Camp.objects.select_for_update().filter(company=obj.company,pk__in=camp_ids).order_by('pk'))
    if not available_employee_ids(obj,day).filter(person__employee=employee).exists():
        raise ValidationError(f'{employee.display_name}: нет фактического размещения в местонахождении, связанном с этим объектом, на {day:%d.%m.%Y}. Заезд и выезд оформляет диспетчер по персоналу.')


def matching_employee(person):
    """Only unambiguous company identities; matching names never merge two people."""
    qs=Employee.objects.filter(company=person.company,is_active=True)
    name=' '.join(person.full_name.split()).casefold()
    if person.employee_number:
        candidates=list(qs.filter(employee_number=person.employee_number)[:2])
        if len(candidates)!=1:return None
        candidate=candidates[0]
        if ' '.join(candidate.display_name.split()).casefold()!=name:return None
    else:
        same_names=[value for value in Person.objects.filter(company=person.company).values_list('full_name',flat=True) if ' '.join(value.split()).casefold()==name]
        if len(same_names)>1:return None
        candidates=[e for e in qs if ' '.join(e.display_name.split()).casefold()==name]
        if len(candidates)!=1:return None
        candidate=candidates[0]
    if Person.objects.filter(employee=candidate).exclude(pk=person.pk).exists():return None
    return candidate


def link_people(company):
    count=0
    with transaction.atomic():
        # Import and manual linking serialize within company, without touching source employee fields.
        from apps.accounts.models import Company
        Company.objects.select_for_update().get(pk=company.pk)
        for employee_id,phone in Person.objects.filter(company=company,employee__isnull=False).exclude(phone='').values_list('employee_id','phone'):
            Employee.objects.filter(pk=employee_id,company=company,phone='').update(phone=phone)
        for person in Person.objects.select_for_update().filter(company=company,employee=None):
            employee=matching_employee(person)
            if employee:
                if person.phone and not employee.phone:
                    employee.phone=person.phone;employee.save(update_fields=['phone','updated_at'])
                person.employee=employee;person.save(update_fields=['employee','updated_at']);count+=1
    return count


def person_for(employee):
    person=Person.objects.filter(company=employee.company,employee=employee).first()
    if person:return person
    candidates=Person.objects.filter(company=employee.company,employee=None)
    if employee.employee_number:candidates=candidates.filter(employee_number=employee.employee_number)
    else:candidates=candidates.filter(full_name=employee.display_name)
    matches=list(candidates[:2])
    if not matches and employee.employee_number:
        matches=[p for p in Person.objects.filter(company=employee.company,employee=None,employee_number='') if ' '.join(p.full_name.split()).casefold()==' '.join(employee.display_name.split()).casefold()][:2]
    if matches and (len(matches)!=1 or matching_employee(matches[0])!=employee):raise ValidationError(f'{employee.display_name}: неоднозначная кадровая карточка. Уточните связь в реестре сотрудников.')
    if len(matches)==1 and matching_employee(matches[0])==employee:
        person=matches[0];person.employee=employee;person.save(update_fields=['employee','updated_at']);return person
    if employee.employee_number and Person.objects.filter(company=employee.company,employee_number=employee.employee_number).exists():
        raise ValidationError(f'{employee.display_name}: табельный номер занят кадровой карточкой. Уточните связь в реестре сотрудников.')
    return Person.objects.create(company=employee.company,employee=employee,full_name=employee.display_name,employee_number=employee.employee_number,phone=employee.phone)


def versions(company,people):
    result={str(p.pk):[0,None] for p in people}
    for row in CampStay.objects.filter(company=company,person_id__in=result).values('person_id').annotate(count=Count('pk'),latest=Max('updated_at')):
        result[str(row['person_id'])]=[row['count'],row['latest'].isoformat()]
    return result


def restore_dispatcher_card(user, person, comment):
    if person.dispatcher_removed_at:
        removal={'removed_at':person.dispatcher_removed_at.isoformat(),'removed_by':person.dispatcher_removed_by_id,
            'reason':person.dispatcher_removal_reason}
        person.dispatcher_removed_at=None
        person.dispatcher_removed_by=None
        person.dispatcher_removal_reason=''
        person.save(update_fields=['dispatcher_removed_at','dispatcher_removed_by','dispatcher_removal_reason','updated_at'])
        from apps.audit.models import AuditLog
        AuditLog.objects.create(user=user,action='UPDATE',entity_type='personnel.Person',entity_id=str(person.pk),
            old_value=removal,new_value={'dispatcher_removed_at':None},comment=comment)


def movement_snapshot(user):
    people=Person.objects.filter(company=user.company)
    return signing.dumps({'user':user.pk,'company':user.company_id,'versions':versions(user.company,people)},salt=SALT,compress=True)


def check_snapshot(user,signed,people):
    try:payload=signing.loads(signed,salt=SALT,max_age=12*3600)
    except (signing.BadSignature,TypeError):raise ValidationError('Форма перемещения устарела. Обновите список; сохранённые данные останутся на месте.')
    if payload.get('user')!=user.pk or payload.get('company')!=user.company_id:raise ValidationError('Форма другого пользователя или компании.')
    actual=versions(user.company,people)
    for person in people:
        before=payload.get('versions',{}).get(str(person.pk),[0,None])
        if before!=actual[str(person.pk)]:raise ValidationError(f'{person}: размещение уже изменил другой диспетчер. Обновите список.')


def planning_position_name(person,day):
    assignment=person.assignments.filter(cancelled_at=None,assigned_from__lte=day).filter(
        Q(assigned_until=None)|Q(assigned_until__gte=day),Q(replaced_on=None)|Q(replaced_on__gt=day)
    ).select_related('planning_position','group').order_by('-assigned_from','-pk').first()
    if assignment:return str(assignment.planning_position or assignment.group.position or '')
    employee=person.employee if person.employee_id else None
    return employee.display_position if employee else ''


def request_object_pair(person,day,camp):
    assignment=person.assignments.filter(cancelled_at=None,assigned_from__lte=day).filter(
        Q(assigned_until=None)|Q(assigned_until__gte=day),Q(replaced_on=None)|Q(replaced_on__gt=day)
    ).select_related('construction_object__parent').order_by('-assigned_from','-pk').first()
    site=assignment.construction_object if assignment and assignment.construction_object_id else None
    if not site:
        link=camp.object_links.select_related('construction_object__parent').order_by('construction_object__name','pk').first()
        site=link.construction_object if link else None
    return ((site.parent if site and site.parent_id else site),site)


@transaction.atomic
@with_history_actor
def move(user,kind,camp,day,people,employees=(),target=None,comment='',snapshot=None,departure_destination='REST',setup_direct=False,allow_future=False,assign_on_arrival=True):
    if camp.company_id!=user.company_id or target and target.company_id!=user.company_id:raise ValidationError('Местонахождение другой компании.')
    if allow_future:
        pass
    elif setup_direct:
        if not can_setup_direct_movement(user):
            raise ValidationError('Прямой ввод доступен только администратору или диспетчеру по персоналу.')
        require_movement_day(user,day)
    else:require_movement_day(user,day)
    require_backdate_comment(day,comment)
    if kind not in {'ARRIVAL','DEPARTURE','TRANSFER'}:raise ValidationError('Неизвестное действие.')
    if kind=='DEPARTURE' and departure_destination not in {'REST','DISMISSAL'}:raise ValidationError('Выберите причину выезда.')
    if kind=='TRANSFER' and (not target or target.pk==camp.pk):raise ValidationError('Выберите другое местонахождение для перевода.')
    if kind=='ARRIVAL' and not camp.is_active or target and not target.is_active:raise ValidationError('Для заезда выберите действующее местонахождение.')
    from apps.accounts.models import Company
    Company.objects.filter(pk=user.company_id).update(name=F('name'))
    selected={p.pk:p for p in people}
    # Canonical employee lock also serializes production validation and cross-camp moves.
    employee_ids={p.employee_id for p in people if p.employee_id}|{e.pk for e in employees}
    list(Employee.objects.select_for_update().filter(company=user.company,pk__in=employee_ids).order_by('pk'))
    for employee in employees:
        if employee.company_id!=user.company_id or not employee.is_active:raise ValidationError('Выберите действующего сотрудника своей компании.')
        person=person_for(employee);selected[person.pk]=person
    ids=sorted(selected)
    if not ids or len(ids)>300:raise ValidationError('Выберите от 1 до 300 сотрудников.')
    locked=list(Person.objects.select_for_update().filter(company=user.company,pk__in=ids).order_by('pk'))
    if len(locked)!=len(ids):raise ValidationError('Сотрудник другой компании.')
    if snapshot is not None:check_snapshot(user,snapshot,locked)
    locked_camps={row.pk:row for row in Camp.objects.select_for_update().filter(company=user.company,pk__in=[camp.pk]+([target.pk] if target else [])).order_by('pk')}
    camp=locked_camps[camp.pk];target=locked_camps[target.pk] if target else None
    if kind=='ARRIVAL' and not camp.is_active or target and not target.is_active:raise ValidationError('Для заезда выберите действующее местонахождение.')
    for person in locked:
        if not setup_direct and not allow_future:require_movement_day(user,day)
        current=present_stays(user.company,day).filter(person=person).first()
        if kind=='ARRIVAL':
            if current:raise ValidationError(f'{person}: уже находится в {current.camp}. Используйте перевод.')
            stay=CampStay.objects.create(company=user.company,person=person,camp=camp,arrived_on=day,comment=comment,recorded_by=user)
            restore_dispatcher_card(user, person, 'Карточка восстановлена при фактическом заезде.')
        else:
            if not current or current.camp_id!=camp.pk:raise ValidationError(f'{person}: на эту дату не находится в выбранном местонахождении.')
            current.departed_on=day;current.save(update_fields=['departed_on','updated_at'])
            stay=current
            if kind=='TRANSFER':stay=CampStay.objects.create(company=user.company,person=person,camp=target,arrived_on=day,comment=comment,recorded_by=user)
        HousingEvent.objects.create(company=user.company,person=person,date=day,kind=kind,departure_destination=departure_destination if kind=='DEPARTURE' else 'CAMP' if kind=='TRANSFER' else '',from_camp=camp if kind!='ARRIVAL' else None,to_camp=target if kind=='TRANSFER' else camp if kind=='ARRIVAL' else None,stay=stay,comment=comment,recorded_by=user)
        if kind == 'ARRIVAL' and assign_on_arrival:
            from .arrival_assignment import auto_assign
            auto_assign(user, stay)
    if not setup_direct and not allow_future:require_movement_day(user,day)
    return len(locked)


@transaction.atomic
def request_moves(user,kind,camp,day,people,employees=(),target=None,comment='',snapshot=None,departure_destination='REST',approval_batch=None,base_city='',phone_by_employee=None,approval_selections=None,*,defer_batch_task=False):
    if camp.company_id!=user.company_id or target and target.company_id!=user.company_id:raise ValidationError('Местонахождение другой компании.')
    # A request contains a planned movement date, so it may be in the future.
    # The fact-editing window applies only to today and historical dates.
    if day<=timezone.localdate():
        require_movement_day(user,day);require_backdate_comment(day,comment)
    if kind not in {'ARRIVAL','DEPARTURE','TRANSFER'}:raise ValidationError('Неизвестное действие.')
    if kind=='TRANSFER' and (not target or target.pk==camp.pk):raise ValidationError('Выберите другое местонахождение для перевода.')
    normalized_base_city=''
    if kind=='DEPARTURE' and base_city:
        from . import base_cities
        normalized_base_city=base_cities.normalize_name(base_city)
        city=base_cities.find(user.company,normalized_base_city,active=True)
        if city is None:
            if base_cities.find(user.company,normalized_base_city,active=False):
                raise ValidationError('Такой базовый город находится в архиве. Восстановите его в справочнике или выберите другой.')
            city=base_cities.create(company=user.company,name=normalized_base_city)
        normalized_base_city=city.name
    selected={p.pk:p for p in people}
    for employee in employees:
        if employee.company_id!=user.company_id or not employee.is_active:raise ValidationError('Выберите действующего сотрудника своей компании.')
        person=person_for(employee);selected[person.pk]=person
    locked=list(Person.objects.select_for_update().filter(company=user.company,pk__in=sorted(selected)).select_related('employee').order_by('pk'))
    if not locked or len(locked)>300:raise ValidationError('Выберите от 1 до 300 сотрудников.')
    if snapshot is not None:check_snapshot(user,snapshot,locked)
    rows=[]
    for person in locked:
        current=present_stays(user.company,day).filter(person=person).first()
        if kind=='ARRIVAL' and current:raise ValidationError(f'{person}: уже находится в {current.camp}. Используйте перевод.')
        if kind!='ARRIVAL' and (not current or current.camp_id!=camp.pk):raise ValidationError(f'{person}: на эту дату не находится в выбранном местонахождении.')
        employee=person.employee
        request_camp=target if kind=='TRANSFER' else camp
        construction_object,site_object=request_object_pair(person,day,request_camp)
        phone=(employee.phone if employee else '') or person.phone
        if phone_by_employee and employee:
            phone=phone_by_employee.get(str(employee.pk),phone)
        rows.append(MovementReviewRequest(company=user.company,person=person,kind=kind,movement_date=day,
            from_camp=camp if kind!='ARRIVAL' else None,to_camp=target if kind=='TRANSFER' else camp if kind=='ARRIVAL' else None,
            departure_destination=departure_destination if kind=='DEPARTURE' else 'CAMP' if kind=='TRANSFER' else '',requested_by=user,approval_batch=approval_batch,
            employment_kind='TRANSFER' if kind=='TRANSFER' else 'STAFF',planning_position_name=planning_position_name(person,day),position_name=employee.display_position if employee else '',
            department_name=employee.display_department if employee else '',
            construction_object=construction_object,site_object=site_object,site=site_object.name if site_object else request_camp.name,phone=phone,
            base_city=normalized_base_city,travel_status='Ожидается',note=comment))
    from .departure_workflow import create_approval,log,start_movement_route
    for row in rows:
        row.status='PENDING_APPROVAL'
        row.save()
        # Validate each employee within their savepoint. Only the shared task
        # and notifications wait for the remaining employees in the batch.
        start_movement_route(row,approval_selections)
        if not approval_batch:create_approval(row)
        log(row,user,'Отправлено на согласование руководителю')
    if approval_batch and not defer_batch_task:create_approval(rows[0])
    return len(rows)


def process_moves_partially(operation,user,kind,camp,day,people,employees=(),**options):
    """Save each selected employee independently and report rejected rows."""
    selected=[]
    for person in people:selected.append((person.employee,person))
    known={person.employee_id for _,person in selected if person.employee_id}
    for employee in employees:
        if employee.pk not in known:selected.append((employee,None))
    saved=[];excluded=[]
    for employee,person in selected:
        try:
            count=operation(user,kind,camp,day,[person] if person else [],employees=[] if person else [employee],**options)
        except ValidationError as exc:
            excluded.append({'employee':employee,'reason':'; '.join(exc.messages)})
        except IntegrityError:
            excluded.append({'employee':employee,'reason':'Данные сотрудника изменились одновременно с сохранением. Повторите операцию.'})
        else:
            if count:saved.append(employee)
    return saved,excluded


@transaction.atomic
@with_history_actor
def cancel_stay(user,stay,reason,version):
    if stay.company_id!=user.company_id:raise ValidationError('Размещение другой компании.')
    if not reason.strip():raise ValidationError('Укажите причину отмены.')
    from apps.accounts.models import Company
    Company.objects.filter(pk=user.company_id).update(name=F('name'))
    if stay.person.employee_id:Employee.objects.select_for_update().get(pk=stay.person.employee_id,company=user.company)
    Person.objects.select_for_update().get(pk=stay.person_id,company=user.company)
    current=CampStay.objects.select_for_update().get(pk=stay.pk,company=user.company)
    require_fact_day(user,current.arrived_on)
    if current.updated_at.isoformat()!=version or current.cancelled_at:raise ValidationError('Запись уже изменена. Обновите историю.')
    current.cancelled_at=timezone.now();current.cancelled_by=user;current.cancellation_reason=reason.strip();current.save()
    HousingEvent.objects.create(company=user.company,person=current.person,date=timezone.localdate(),kind='CANCEL',from_camp=current.camp,stay=current,comment=reason,recorded_by=user)
    require_fact_day(user,current.arrived_on)


def schedule_slot(person,slots=None):
    if slots is not None:slots=[slot for slot in slots if not slot.cancelled_at]
    if person.schedule_slot_id and not person.schedule_slot.cancelled_at and person.schedule_slot.person_id==person.pk and person.schedule_slot.company_id==person.company_id and (slots is None or any(slot.pk==person.schedule_slot_id for slot in slots)):return person.schedule_slot
    slots=sorted(slots,key=lambda row:-row.pk) if slots is not None else list(person.assignments.filter(cancelled_at=None).select_related('pattern','group__board').order_by('-pk'))
    if len(slots)==1:return slots[0]
    if slots and len({(s.pattern_id,str(sorted(s.calendar.items()))) for s in slots})==1:return slots[0]
    return None


@transaction.atomic
def bootstrap_legacy(company,slots=None,*,user=None):
    if user and user.company_id!=company.pk:raise ValidationError('Импорт другой компании.')
    from core.fact_history import history_actor
    with history_actor(user):
        dates=_bootstrap_legacy(company,slots,user)
        if user:
            for day in dates:require_fact_day(user,day)


def _bootstrap_legacy(company,slots,user):
    """Preserve source values; infer residence only from consistent explicit actual dates."""
    slots=list((slots if slots is not None else StaffingSlot.objects.filter(company=company)).filter(cancelled_at=None).select_related('person','housing_camp'))
    camps={' '.join(c.name.split()).casefold():c for c in Camp.objects.filter(company=company)}
    by_person={};seeded_dates=[]
    for slot in slots:
        name=' '.join(slot.camp.split())
        if name and not slot.housing_camp_id:
            camp=camps.get(name.casefold())
            if camp is None:
                camp=Camp.objects.create(company=company,name=name);camps[name.casefold()]=camp
            slot.housing_camp=camp;slot.save(update_fields=['housing_camp','updated_at'])
        if slot.person_id:by_person.setdefault(slot.person_id,[]).append(slot)
    for person_id,rows in by_person.items():
        person=rows[0].person
        if not person.employee_id:
            employee=matching_employee(person)
            if employee:person.employee=employee;person.save(update_fields=['employee','updated_at'])
        if not person.schedule_slot_id:
            selected=schedule_slot(person)
            if selected:person.schedule_slot=selected;person.save(update_fields=['schedule_slot','updated_at'])
        if CampStay.objects.filter(company=company,person=person).exists():continue
        eligible=[s for s in rows if s.housing_camp_id and s.arrival_date and s.arrival_date<=timezone.localdate() and s.status=='МВ']
        if eligible and len({(s.housing_camp_id,s.arrival_date) for s in eligible})==1:
            row=eligible[0]
            if user:require_fact_day(user,row.arrival_date)
            seeded_dates.append(row.arrival_date)
            stay=CampStay.objects.create(company=company,person=person,camp=row.housing_camp,arrived_on=row.arrival_date,comment='Перенесено из кадровой таблицы',recorded_by=user)
            HousingEvent.objects.create(company=company,person=person,date=row.arrival_date,kind='ARRIVAL',to_camp=row.housing_camp,stay=stay,comment=stay.comment)
        elif not eligible:
            closed=[s for s in rows if s.status=='МО' and s.housing_camp_id and s.arrival_date and s.departure_date and s.arrival_date<s.departure_date<=timezone.localdate()]
            if closed and len({(s.housing_camp_id,s.arrival_date,s.departure_date) for s in closed})==1:
                row=closed[0]
                if user:
                    require_fact_day(user,row.arrival_date);require_fact_day(user,row.departure_date)
                seeded_dates.extend([row.arrival_date,row.departure_date])
                CampStay.objects.create(company=company,person=person,camp=row.housing_camp,arrived_on=row.arrival_date,departed_on=row.departure_date,comment='Перенесено из кадровой таблицы',recorded_by=user)

    return seeded_dates


def schedule_snapshot(person):
    return signing.dumps({'person':person.pk,'company':person.company_id,'updated':person.updated_at.isoformat(),
        'slots':{str(pk):updated.isoformat() for pk,updated in person.assignments.values_list('pk','updated_at')}},salt=SALT+'-schedule',compress=True)


def check_schedule(person,signed,slot):
    try:data=signing.loads(signed,salt=SALT+'-schedule',max_age=12*3600)
    except (signing.BadSignature,TypeError):raise ValidationError('Форма графика устарела. Обновите её перед сохранением.')
    if data.get('person')!=person.pk or data.get('company')!=person.company_id or data.get('updated')!=person.updated_at.isoformat():raise ValidationError('Карточка или основной график сотрудника уже изменены. Обновите форму.')
    if slot and data.get('slots',{}).get(str(slot.pk))!=slot.updated_at.isoformat():raise ValidationError('Эту строку графика уже изменил другой диспетчер. Обновите форму; его изменения сохранены.')
