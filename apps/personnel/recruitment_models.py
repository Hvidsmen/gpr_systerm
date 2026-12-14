"""Recruitment requests and candidates; neither is a production employee."""
import re
from pathlib import Path
from uuid import uuid4
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.db import models, transaction
from django.utils import timezone
from django.utils.functional import cached_property
from .models import PersonnelModel


RECRUITMENT_STAGES = [
    ('NEW','Новый'),
    ('SCREENING','На рассмотрении'),
    ('HR_INTERVIEW','Собеседование HR'),
    ('MANAGER_APPROVAL','Направлен на согласование Заказчику'),
    ('SECURITY_CHECK','На СБ'),
    ('SECURITY_REJECTED','Не согласован СБ'),
    ('MEDICAL_DOCUMENTS','На МК'),
    ('MEDICAL_REJECTED','Не прошёл МК (по состоянию здоровья)'),
    ('PASS_PROCESSING','На пропуске'),
    ('PASS_REJECTED','Отказ в пропуске'),
    ('SELECTED','Отобран'),
    ('READY','Готов к заезду'),
    ('TRANSFERRED','Поставлен на заезд'),
    ('ARRIVAL_APPROVED','Заезд согласован'),
    ('ARRIVED','Заехал'),
    ('EMPLOYED','Трудоустроен'),
    ('DISMISSED','Уволен'),
    ('RESERVE','Резерв'),
    ('REJECTED','Отказ работодателя'),
    ('WITHDRAWN','Отказ кандидата'),
    ('NOT_REQUIRED','Не потребовался'),
    ('NO_SHOW','Не заехал'),
    ('BLACKLIST','Черный список'),
]
RECRUITMENT_TERMINAL_STAGES={
    'REJECTED','WITHDRAWN','NOT_REQUIRED','NO_SHOW','BLACKLIST',
    'SECURITY_REJECTED','MEDICAL_REJECTED','PASS_REJECTED',
}
RECRUITMENT_SYSTEM_STAGES={'TRANSFERRED','ARRIVAL_APPROVED','ARRIVED','EMPLOYED','DISMISSED'}
POOL_UNAVAILABLE_STAGES=RECRUITMENT_TERMINAL_STAGES|RECRUITMENT_SYSTEM_STAGES
RECRUITMENT_APPROVAL_FLOW=('MANAGER_APPROVAL','SECURITY_CHECK','MEDICAL_DOCUMENTS','PASS_PROCESSING','READY')

INVALID_RECRUITMENT_SPECIALIST_NAMES={'нет','не назначен','ответственный hr','фио','nan','none','null'}
INVALID_RECRUITMENT_SPECIALIST_FRAGMENTS=(
    'отказ','кандидат ','готов после','готов к ','готов с ','готово ','по готовности','не готов',
    'билет','уволь','обстоятель','уточн','узнаю','другую компанию','агентств','штат ',
    'семейн','не выходит на работу','попросил отменить','причину сообщит',
)
RECRUITMENT_SPECIALIST_DATE_RE=re.compile(
    r'(?:\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}[-./]\d{1,2}[-./]\d{4})(?:[ t]\d{1,2}:\d{2}(?::\d{2})?)?'
)


def normalize_recruitment_specialist_name(value):
    """Return a human HR name, discarding spreadsheet errors, dates and placeholders."""
    name=' '.join(str(value or '').split())
    folded=name.casefold()
    if (not name or folded in INVALID_RECRUITMENT_SPECIALIST_NAMES or folded=='готов'
            or any(fragment in folded for fragment in INVALID_RECRUITMENT_SPECIALIST_FRAGMENTS) or name.startswith('#')
            or RECRUITMENT_SPECIALIST_DATE_RE.fullmatch(name) or not any(character.isalpha() for character in name)):
        return ''
    return name


class RecruitmentStorage(FileSystemStorage):
    @property
    def base_location(self):
        # Reuse the existing private backup / staging isolation boundary.
        return Path(settings.ACTUATION_FILES_ROOT) / 'recruitment'
    @property
    def location(self):return str(Path(self.base_location).resolve())
    @property
    def base_url(self):return None


def resume_storage():return RecruitmentStorage()
def resume_path(instance, filename):return f'{instance.company_id}/{uuid4().hex}'


class RecruitmentSpecialist(PersonnelModel):
    name=models.CharField('Ответственный HR',max_length=250)
    user=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True,
        related_name='recruitment_specialist_profiles',verbose_name='Пользователь портала')
    is_active=models.BooleanField('Доступен для выбора',default=True)
    class Meta:
        ordering=['name','pk']
        constraints=[models.UniqueConstraint(fields=['company','name'],name='personnel_unique_recruitment_specialist')]
    def __str__(self):return self.name
    def clean(self):
        super().clean()
        self.name=normalize_recruitment_specialist_name(self.name)
        if not self.name:raise ValidationError({'name':'Укажите корректное ФИО или краткое имя HR.'})
        if self.user_id and self.user.company_id!=self.company_id:raise ValidationError({'user':'Пользователь другой компании.'})


class TalentPoolCandidate(PersonnelModel):
    full_name=models.CharField('ФИО',max_length=250)
    phone=models.CharField('Телефон',max_length=80,blank=True)
    notes=models.TextField('Комментарий',blank=True)
    source_data=models.JSONField('Данные источника',default=dict,blank=True)
    position=models.ForeignKey('resources.Position',on_delete=models.SET_NULL,null=True,blank=True,
        related_name='talent_pool_candidates',verbose_name='Должность')
    construction_object=models.ForeignKey('projects.ConstructionObject',on_delete=models.SET_NULL,null=True,blank=True,
        related_name='talent_pool_candidates',verbose_name='Объект / проект')
    camp=models.ForeignKey('personnel.Camp',on_delete=models.SET_NULL,null=True,blank=True,
        related_name='talent_pool_candidates',verbose_name='Местонахождение')
    base_city=models.ForeignKey('personnel.BaseCity',on_delete=models.SET_NULL,null=True,blank=True,
        related_name='talent_pool_candidates',verbose_name='Базовый город')
    ready_for_arrival=models.BooleanField('Готов к заезду',default=False)
    ready_for_arrival_on=models.DateField('Дата готовности к заезду',null=True,blank=True)
    manager_approved=models.BooleanField('Согласован непосредственным руководителем',default=False)
    manager_approved_on=models.DateField('Дата согласования руководителем',null=True,blank=True)
    security_approved=models.BooleanField('Согласован СБ',default=False)
    security_approved_on=models.DateField('Дата согласования СБ',null=True,blank=True)
    medical_exam_passed=models.BooleanField('Медицинский осмотр пройден',default=False)
    medical_exam_on=models.DateField('Дата медицинского осмотра',null=True,blank=True)
    pass_documents_sent=models.BooleanField('Документы направлены на пропуск',default=False)
    pass_documents_sent_on=models.DateField('Дата направления документов на пропуск',null=True,blank=True)
    pass_ready=models.BooleanField('Пропуск сделан',default=False)
    pass_ready_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True,
        related_name='+',verbose_name='Подтвердил выдачу пропуска')
    pass_confirmed_at=models.DateTimeField('Время подтверждения выдачи',null=True,blank=True)
    pass_ready_on=models.DateField('Дата готовности пропуска',null=True,blank=True)
    responsible_hr=models.ForeignKey(RecruitmentSpecialist,on_delete=models.SET_NULL,null=True,blank=True,
        related_name='candidates',verbose_name='Ответственный HR')
    employed_employee=models.ForeignKey('resources.Employee',on_delete=models.PROTECT,null=True,blank=True,
        related_name='talent_pool_sources',verbose_name='Сотрудник ЗУП')
    employed_at=models.DateTimeField('Подтверждено трудоустройство',null=True,blank=True)
    stage=models.CharField('Этап воронки',max_length=24,choices=RECRUITMENT_STAGES,default='NEW')
    stage_started_at=models.DateTimeField('Начало текущего этапа',default=timezone.now,db_index=True)
    is_active=models.BooleanField('Доступен для вакансий',default=True)
    archived_at=models.DateTimeField('Перенесён в архив',null=True,blank=True)
    archived_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True,
        related_name='+',verbose_name='Перенёс в архив')
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name='talent_pool_candidates')
    class Meta:
        ordering=['full_name','pk']
        constraints=[models.UniqueConstraint(fields=['company','employed_employee'],condition=models.Q(employed_employee__isnull=False),name='talent_pool_one_zup_employee')]
    def __str__(self):return self.full_name
    @classmethod
    def from_db(cls,db,field_names,values):
        instance=super().from_db(db,field_names,values)
        instance._loaded_stage=instance.stage
        return instance
    @transaction.atomic
    def save(self,*args,**kwargs):
        loaded_stage=getattr(self,'_loaded_stage',None)
        if self._state.adding:
            if not self.stage_started_at:self.stage_started_at=timezone.now()
        elif loaded_stage is not None and loaded_stage!=self.stage:
            self.stage_started_at=timezone.now()
            if kwargs.get('update_fields') is not None:
                kwargs['update_fields']=set(kwargs['update_fields'])|{'stage_started_at'}
        fields=kwargs.get('update_fields')
        if not self.pass_ready and (fields is None or 'pass_ready' in fields):
            self.pass_ready_by=None
            self.pass_confirmed_at=None
            if fields is not None:
                kwargs['update_fields']=set(fields)|{'pass_ready_by','pass_confirmed_at'}
        result=super().save(*args,**kwargs)
        if 'PASS_PROCESSING' in (loaded_stage,self.stage):
            from .pass_tasks import sync_pass_task
            sync_pass_task(self)
        self._loaded_stage=self.stage
        return result
    def clean(self):
        super().clean()
        for field in ('responsible_hr','position','construction_object','camp','base_city','employed_employee'):
            value=getattr(self,field,None)
            if value and value.company_id!=self.company_id:raise ValidationError({field:'Выберите значение своей компании.'})
        pairs=(('ready_for_arrival','ready_for_arrival_on'),('manager_approved','manager_approved_on'),
            ('security_approved','security_approved_on'),('medical_exam_passed','medical_exam_on'),
            ('pass_documents_sent','pass_documents_sent_on'),('pass_ready','pass_ready_on'))
        errors={date_field:'Укажите дату подтверждения.' for flag,date_field in pairs if getattr(self,flag) and not getattr(self,date_field)}
        errors.update({date_field:'Сначала установите соответствующий флажок.' for flag,date_field in pairs if not getattr(self,flag) and getattr(self,date_field)})
        if self.pass_ready and not self.pass_documents_sent:
            errors['pass_documents_sent']='Сначала отметьте, что документы направлены на пропуск.'
        if errors:raise ValidationError(errors)
    @cached_property
    def dudinka_arrival(self):
        rows=getattr(self,'_prefetched_objects_cache',{}).get('vacancy_candidates')
        if rows is None:rows=self.vacancy_candidates.select_related('arrival__movement_request').all()
        requests=[]
        for row in rows:
            arrival=getattr(row,'arrival',None);movement=getattr(arrival,'movement_request',None) if arrival else None
            if movement and movement.kind=='ARRIVAL' and movement.status!='CANCELLED':requests.append(movement)
        actual=[row for row in requests if row.hub_arrived_on]
        if actual:
            row=max(actual,key=lambda item:(item.hub_arrived_on,item.pk))
            return {'date':row.hub_arrived_on,'actual':True}
        planned=[row for row in requests if row.tickets_ready and row.movement_date]
        if planned:
            row=max(planned,key=lambda item:(item.movement_date,item.pk))
            return {'date':row.movement_date,'actual':False}
        return None
    @property
    def source_application_count(self):
        return sum(1 for event in (self.source_data or {}).get('funnel_sources',[]) if event.get('sheet')=='План найма')


class TalentPoolStageEvent(PersonnelModel):
    candidate=models.ForeignKey(TalentPoolCandidate,on_delete=models.CASCADE,related_name='stage_events')
    from_stage=models.CharField('Предыдущий этап',max_length=24,choices=RECRUITMENT_STAGES)
    to_stage=models.CharField('Новый этап',max_length=24,choices=RECRUITMENT_STAGES)
    actor=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,null=True,blank=True,
        related_name='talent_pool_stage_events')
    note=models.TextField('Комментарий',blank=True)
    class Meta:ordering=['-created_at','-pk']
    def clean(self):
        super().clean()
        if self.candidate_id and self.candidate.company_id!=self.company_id:raise ValidationError('Кандидат другой компании.')
        if self.actor_id and self.actor.company_id!=self.company_id:raise ValidationError('Автор другой компании.')


class TalentPoolDocument(PersonnelModel):
    KINDS=[('BASE','Базовый пакет документов'),('MANAGER','Согласование Заказчика'),('SECURITY','Согласование СЭБ')]
    candidate=models.ForeignKey(TalentPoolCandidate,on_delete=models.CASCADE,related_name='documents')
    kind=models.CharField('Раздел документов',max_length=12,choices=KINDS,db_index=True)
    file=models.FileField(storage=resume_storage,upload_to=resume_path)
    original_name=models.CharField(max_length=255)
    size=models.PositiveBigIntegerField()
    uploaded_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT,related_name='talent_pool_documents')
    class Meta:ordering=['kind','created_at','pk']
    def clean(self):
        super().clean()
        if self.candidate_id and self.candidate.company_id!=self.company_id:raise ValidationError('Кандидат другой компании.')
        if self.uploaded_by_id and self.uploaded_by.company_id!=self.company_id:raise ValidationError('Автор другой компании.')


class RecruitmentRequest(PersonnelModel):
    CLOSE_KINDS=[('AUTO','Автоматически'),('FORCED','Принудительно')]
    APPROVAL_STATUSES=[
        ('APPROVED','Согласовано'),
        ('PROJECT_APPROVAL','На согласовании у руководителя проекта / начальника участка'),
        ('LABOR_APPROVAL','На согласовании у главного эксперта по экономике труда и заработной плате'),
        ('RETURNED','Возвращено на доработку'),
    ]
    construction_object = models.ForeignKey('projects.ConstructionObject', on_delete=models.PROTECT, verbose_name='Объект')
    camp = models.ForeignKey('personnel.Camp', on_delete=models.PROTECT, null=True, blank=True,
        related_name='recruitment_requests', verbose_name='Местонахождение')
    position = models.CharField('Должность', max_length=250)
    position_ref=models.ForeignKey('resources.Position',on_delete=models.PROTECT,null=True,blank=True,
        related_name='recruitment_requests',verbose_name='Должность из справочника')
    quantity = models.PositiveIntegerField('Требуется человек')
    required_on = models.DateField('Нужны на объекте к')
    requirements = models.TextField('Требования и комментарий', blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='recruitment_requests')
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='recruitment_assignments', null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    closed_at=models.DateTimeField('Подбор закрыт',null=True,blank=True,db_index=True)
    closed_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True,
        related_name='closed_recruitment_requests',verbose_name='Кто закрыл подбор')
    close_kind=models.CharField('Способ закрытия',max_length=8,choices=CLOSE_KINDS,blank=True)
    close_reason=models.TextField('Причина закрытия',blank=True)
    approval_status=models.CharField('Статус согласования',max_length=24,choices=APPROVAL_STATUSES,
        default='APPROVED',db_index=True)
    approval_round=models.PositiveIntegerField('Раунд согласования',default=0)
    approval_route=models.JSONField('Маршрут согласования',default=dict,blank=True)
    approved_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True,
        related_name='+',verbose_name='Кто окончательно согласовал')
    approved_at=models.DateTimeField('Когда окончательно согласовано',null=True,blank=True)
    revision = models.PositiveIntegerField(default=0)
    class Meta:
        ordering = ['required_on', 'pk']
        constraints = [models.CheckConstraint(condition=models.Q(quantity__gt=0), name='recruitment_positive_quantity')]
    def __str__(self):return f'Заявка №{self.pk} · {self.position}'
    def clean(self):
        super().clean()
        for field in ('construction_object','camp','position_ref','created_by','assigned_to','closed_by','approved_by'):
            if getattr(self, field+'_id') and getattr(self, field).company_id != self.company_id:
                raise ValidationError({field:'Выберите запись своей компании.'})
        if not self.quantity:raise ValidationError({'quantity':'Укажите хотя бы одного человека.'})


class RecruitmentCandidate(PersonnelModel):
    STATES = RECRUITMENT_STAGES
    request = models.ForeignKey(RecruitmentRequest, on_delete=models.PROTECT, related_name='candidates')
    pool_candidate=models.ForeignKey(TalentPoolCandidate,on_delete=models.PROTECT,null=True,blank=True,related_name='vacancy_candidates',verbose_name='Кандидат из пула')
    full_name = models.CharField('ФИО кандидата', max_length=250)
    phone = models.CharField('Телефон', max_length=80, blank=True)
    normalized_name=models.CharField(max_length=250,blank=True,editable=False)
    normalized_phone=models.CharField(max_length=32,blank=True,editable=False)
    status = models.CharField('Статус', max_length=24, choices=STATES, default='NEW')
    ready_on = models.DateField('Готов к заезду с', null=True, blank=True)
    notes = models.TextField('Комментарий по кандидату', blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='recruitment_candidates')
    revision = models.PositiveIntegerField(default=0)
    class Meta:
        ordering = ['created_at','pk']
        indexes=[models.Index(fields=['company','normalized_name','normalized_phone'],name='candidate_identity')]
    def __str__(self):return self.full_name
    @property
    def can_handoff(self):return bool(self.ready_on and self.status not in RECRUITMENT_TERMINAL_STAGES|RECRUITMENT_SYSTEM_STAGES)
    def clean(self):
        super().clean()
        if self.request_id and self.request.company_id != self.company_id:raise ValidationError('Заявка другой компании.')
        if self.pool_candidate_id and self.pool_candidate.company_id!=self.company_id:raise ValidationError('Кандидат общего пула другой компании.')
        if self.created_by_id and self.created_by.company_id != self.company_id:raise ValidationError('Автор другой компании.')
        if self.status in {'READY','TRANSFERRED','ARRIVAL_APPROVED','ARRIVED'} and not self.ready_on:raise ValidationError({'ready_on':'Укажите дату готовности.'})
    def save(self,*args,**kwargs):
        self.normalized_name=' '.join((self.full_name or '').split()).casefold()
        self.normalized_phone=''.join(character for character in (self.phone or '') if character.isdigit())
        return super().save(*args,**kwargs)


class ArrivalPreparation(PersonnelModel):
    STATES = [('EXPECTED','Ожидается'), ('ARRIVED','Заезд подтверждён'), ('CANCELLED','Подготовка отменена')]
    candidate = models.OneToOneField(RecruitmentCandidate, on_delete=models.PROTECT, related_name='arrival')
    expected_on = models.DateField('Плановая дата заезда')
    camp = models.ForeignKey('personnel.Camp', on_delete=models.PROTECT, null=True, blank=True, verbose_name='Местонахождение')
    employee = models.ForeignKey('resources.Employee', on_delete=models.PROTECT, null=True, blank=True, verbose_name='Оформленный сотрудник')
    status = models.CharField(max_length=12, choices=STATES, default='EXPECTED')
    actual_stay = models.OneToOneField('personnel.CampStay', on_delete=models.PROTECT, null=True, blank=True, related_name='recruitment_arrival')
    movement_request = models.OneToOneField('personnel.MovementReviewRequest',on_delete=models.PROTECT,null=True,blank=True,related_name='recruitment_arrival')
    handed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='handed_candidates')
    notes = models.TextField('Комментарий к заезду', blank=True)
    revision = models.PositiveIntegerField(default=0)
    class Meta:
        ordering = ['expected_on','pk']
        constraints = [models.UniqueConstraint(fields=['company','employee'], condition=models.Q(status='EXPECTED',employee__isnull=False), name='recruitment_one_expected_employee')]
    @property
    def actually_arrived(self):return bool(self.actual_stay_id and self.actual_stay.cancelled_at is None)
    def clean(self):
        super().clean()
        for field in ('candidate','camp','employee','actual_stay','handed_by'):
            if getattr(self,field+'_id') and getattr(self,field).company_id != self.company_id:raise ValidationError({field:'Запись другой компании.'})
        if self.candidate_id and self.candidate.ready_on and self.expected_on < self.candidate.ready_on:
            raise ValidationError({'expected_on':'Дата заезда раньше готовности кандидата.'})
        if self.actual_stay_id and (not self.employee_id or self.actual_stay.person.employee_id != self.employee_id or self.actual_stay.camp_id != self.camp_id):
            raise ValidationError('Подтверждённое размещение не соответствует сотруднику или местонахождению.')


class CandidateDocument(PersonnelModel):
    candidate = models.ForeignKey(RecruitmentCandidate, on_delete=models.PROTECT, related_name='documents')
    file = models.FileField(storage=resume_storage, upload_to=resume_path)
    original_name = models.CharField(max_length=255)
    size = models.PositiveBigIntegerField()
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='candidate_documents')
    class Meta:ordering = ['created_at','pk']
    def clean(self):
        super().clean()
        if self.candidate_id and self.candidate.company_id != self.company_id:raise ValidationError('Кандидат другой компании.')
        if self.uploaded_by_id and self.uploaded_by.company_id != self.company_id:raise ValidationError('Автор другой компании.')


class RecruitmentEvent(PersonnelModel):
    request = models.ForeignKey(RecruitmentRequest, on_delete=models.PROTECT, related_name='events')
    candidate = models.ForeignKey(RecruitmentCandidate, on_delete=models.PROTECT, null=True, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    description = models.TextField()
    class Meta:ordering = ['-created_at','-pk']
    def clean(self):
        super().clean()
        if self.request.company_id != self.company_id or self.actor.company_id != self.company_id:raise ValidationError('Событие другой компании.')
        if self.candidate_id and self.candidate.request_id != self.request_id:raise ValidationError('Кандидат другой заявки.')
