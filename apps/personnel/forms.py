from datetime import timedelta
from django import forms
from django.db.models import Q
from apps.resources.models import Position
from .models import BaseCity, Board, MovementExcelSiteMapping, MovementReviewRequest, Person, StaffingGroup, StaffingSlot, ZupWorkSchedule
from .employee_widgets import RemoteEmployeeSelect, RemoteEmployeeSelectMultiple
from .movement_excel_sites import project_for_site
from . import base_cities


class StyledModelForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for f in self.fields.values():
            f.widget.attrs['class'] = 'form-select' if isinstance(f.widget, forms.Select) else 'form-control'
            if isinstance(f, forms.DateField): f.widget = forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date', 'class': 'form-control'})
            if isinstance(f.widget, forms.Textarea): f.widget.attrs['rows'] = 3


class NewEmployeeRegistrationForm(forms.Form):
    employee_number=forms.CharField(label='Табельный номер ЗУП',max_length=60)
    position=forms.ModelChoiceField(label='Должность',queryset=Position.objects.none())
    schedule=forms.ModelChoiceField(label='График работы',queryset=ZupWorkSchedule.objects.none())
    phone=forms.CharField(label='Номер телефона',max_length=80)
    def __init__(self,*args,company,initial=None,**kwargs):
        super().__init__(*args,initial=initial,**kwargs)
        self.fields['position'].queryset=Position.objects.filter(company=company).order_by('name')
        self.fields['schedule'].queryset=ZupWorkSchedule.objects.filter(company=company,is_active=True).order_by('name')
        for field in self.fields.values():field.widget.attrs['class']='form-select' if isinstance(field.widget,forms.Select) else 'form-control'


class BoardForm(StyledModelForm):
    class Meta:
        model = Board
        fields = ['name', 'project', 'site']


class PersonForm(StyledModelForm):
    class Meta:
        model = Person
        fields = ['employee','full_name', 'employee_number', 'phone', 'notes']
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        from apps.resources.models import Employee
        from django.db.models import Q
        current=self.instance.employee_id if self.instance.pk else None
        self.fields['employee'].widget=RemoteEmployeeSelect()
        self.fields['employee'].queryset=Employee.objects.filter(company=self.instance.company).filter(Q(is_active=True)|Q(pk=current)).select_related('position').order_by('last_name','first_name','middle_name','employee_number','pk')
        self.fields['employee'].label_from_instance=lambda e:e.display_name+(' · № '+e.employee_number if e.employee_number else '')+(' · '+str(e.position) if e.position_id else '')+(' · Архивный, сохранённая связь' if not e.is_active else '')
        self.fields['full_name'].required=False
        self.fields['employee'].help_text='Для новой связи доступны только активные сотрудники. После заезда в подходящее местонахождение сотрудник станет доступен в производственном факте.'
    def clean(self):
        data=super().clean();employee=data.get('employee')
        if self.instance.pk and self.instance.employee_id and self.instance.employee_id!=(employee.pk if employee else None) and self.instance.stays.exists():self.add_error('employee','У карточки уже есть история размещения. Связь сотрудника с историей нельзя заменить.')
        if employee:
            data['full_name']=data.get('full_name') or employee.display_name
            data['employee_number']=data.get('employee_number') or employee.employee_number
        if not data.get('full_name'):self.add_error('full_name','Укажите ФИО или выберите сотрудника.')
        return data


class GroupForm(StyledModelForm):
    class Meta:
        model = StaffingGroup
        fields = ['position', 'attendance_plan', 'staffing_plan']


class SlotForm(StyledModelForm):
    def clean(self):
        data=super().clean()
        if self.data.get('status') and not data.get('person'):raise forms.ValidationError('У вакансии не может быть фактического статуса.')
        return data
    class Meta:
        model = StaffingSlot
        fields = ['person', 'housing_camp', 'pattern', 'comment']
    def __init__(self, *args, board, **kwargs):
        super().__init__(*args, **kwargs)
        from .models import Camp
        self.fields['housing_camp'].queryset=Camp.objects.filter(company_id=board.company_id)
        self.fields['housing_camp'].label='Местонахождение в строке графика'
        self.fields['housing_camp'].help_text='Фактические заезды, выезды и переводы оформляются в разделе «Местонахождения».'
        self.fields['person'].queryset = Person.objects.filter(company_id=board.company_id)
        self.fields['pattern'].queryset = board.patterns.all()


class CalendarForm(forms.Form):
    start = forms.DateField(label='С даты', widget=forms.DateInput(attrs={'type':'date', 'class':'form-control'}))
    end = forms.DateField(label='По дату', widget=forms.DateInput(attrs={'type':'date', 'class':'form-control'}))
    code = forms.CharField(label='Код дня: часы, МВ, МО, В или ДП. Пусто — вернуть график', max_length=10, required=False, widget=forms.TextInput(attrs={'class':'form-control'}))
    def clean(self):
        data = super().clean(); start, end = data.get('start'), data.get('end')
        if start and end and (end < start or (end-start).days > 730): raise forms.ValidationError('Период должен быть от 1 дня до 2 лет.')
        code = data.get('code', '').strip().upper()
        if code and code not in {'МО','МВ','В','ДП'}:
            try:
                number = float(code.replace(',', '.'))
                if not 0 <= number <= 24: raise ValueError
                code = str(number).rstrip('0').rstrip('.') if '.' in str(number) else str(number)
            except ValueError: raise forms.ValidationError('Укажите часы от 0 до 24 или код МВ, МО, В, ДП.')
        data['code'] = code
        return data


class ImportForm(forms.Form):
    name = forms.CharField(label='Название таблицы', max_length=200, initial='Нефтепровод', widget=forms.TextInput(attrs={'class':'form-control'}))
    file = forms.FileField(label='Файл Excel, лист «Нефтепровод»', widget=forms.ClearableFileInput(attrs={'class':'form-control','accept':'.xlsx'}))
    confirm = forms.BooleanField(label='Подтверждаю загрузку показанных данных', required=False)


class PatternForm(forms.Form):
    name = forms.CharField(label='Название графика', max_length=150)
    kind = forms.CharField(label='Вид графика (например, М или Ж)', max_length=20, required=False)
    anchor = forms.DateField(label='Первый день вахтового цикла', widget=forms.DateInput(format='%Y-%m-%d',attrs={'type':'date'}))
    start = forms.DateField(label='Календарь с', widget=forms.DateInput(format='%Y-%m-%d',attrs={'type':'date'}))
    end = forms.DateField(label='Календарь по', widget=forms.DateInput(format='%Y-%m-%d',attrs={'type':'date'}))
    on_days = forms.IntegerField(label='Дней на вахте', min_value=1, max_value=365, initial=60)
    off_days = forms.IntegerField(label='Дней межвахтового отдыха', min_value=1, max_value=365, initial=30)
    hours = forms.DecimalField(label='Часов в каждый день вахты', min_value=0, max_value=24, decimal_places=2, max_digits=4, initial=10)
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        for f in self.fields.values():f.widget.attrs['class']='form-control'
    def clean(self):
        data=super().clean()
        if data.get('start') and data.get('end') and (data['end']<data['start'] or (data['end']-data['start']).days>730):raise forms.ValidationError('Календарь должен быть от 1 дня до 2 лет.')
        return data


class CampForm(StyledModelForm):
    version=forms.CharField(widget=forms.HiddenInput,required=False)
    objects_served=forms.ModelMultipleChoiceField(label='Объекты проекта, доступные сотрудникам этого местонахождения',queryset=None,required=False,widget=forms.SelectMultiple(attrs={'size':8}))
    class Meta:
        from .models import Camp
        model=Camp
        fields=['name','address','is_active']
    def __init__(self,*args,company,**kwargs):
        from apps.projects.models import ConstructionObject
        super().__init__(*args,**kwargs)
        self.instance.company=company
        self.fields['objects_served'].queryset=ConstructionObject.objects.filter(company=company).order_by('name','pk')
        if self.instance.pk:
            self.initial['objects_served']=self.instance.objects_served.values_list('pk',flat=True)
            self.initial['version']=self.instance.updated_at.isoformat();self.fields['version'].required=True
        self.fields['objects_served'].help_text='Одно местонахождение может обслуживать несколько объектов, один объект — несколько местонахождений.'
        self.fields['is_active'].widget=forms.CheckboxInput(attrs={'class':'form-check-input'})


class MovementForm(forms.Form):
    personal_scope=forms.CharField(required=False,widget=forms.HiddenInput)
    recommendation_scope=forms.CharField(required=False,widget=forms.HiddenInput)
    kind=forms.ChoiceField(label='Вид заявки',choices=[('ARRIVAL','Заезд'),('DEPARTURE','Выезд'),('TRANSFER','Перевод в другое местонахождение')])
    date=forms.DateField(label='Плановая дата поездки',widget=forms.DateInput(format='%Y-%m-%d',attrs={'type':'date'}))
    camp=forms.ModelChoiceField(label='Местонахождение заезда / исходное местонахождение',queryset=None)
    position=forms.ModelChoiceField(label='Должность',queryset=Position.objects.none(),required=False,empty_label='Все должности',
        help_text='Выберите должность, затем сотрудника. Если должности ещё нет в справочнике, введите её ниже.')
    new_position_name=forms.CharField(label='Новая должность вручную',max_length=250,required=False,
        help_text='Используется для поиска сотрудников по должности ЗУП, которой ещё нет в локальном справочнике.')
    employees=forms.ModelMultipleChoiceField(label='Сотрудники',queryset=None,widget=RemoteEmployeeSelectMultiple(attrs={
        'size':8,'data-personnel-searchable':'','data-remote-scope':'movement',
        'data-remote-kind-field':'kind','data-remote-camp-field':'camp','data-remote-date-field':'date',
        'data-remote-position-field':'position','data-remote-position-name-field':'new_position_name',
        'data-remote-preserve-selection-fields':'date',
    }))
    target=forms.ModelChoiceField(label='Местонахождение назначения',queryset=None,required=False)
    comment=forms.CharField(label='Комментарий',required=False,widget=forms.Textarea(attrs={'rows':2}),max_length=4000)
    direct_fact=forms.BooleanField(label='Временный режим: провести факт сразу, без заявки',required=False,
        help_text='Используйте только на этапе настройки рабочих мест. Дата может быть сегодняшней или прошедшей; будущий факт запрещён.')
    snapshot=forms.CharField(widget=forms.HiddenInput)
    def __init__(self,*args,company,camp,day,fixed_employee=None,allow_direct=False,lightweight=False,**kwargs):
        from .models import Camp
        from .housing import present_stays
        from apps.resources.models import Employee
        # A future date is valid for a planned request, never for a factual
        # movement. Hide the temporary direct-fact switch in that case.
        from django.utils import timezone
        allow_direct=allow_direct and day<=timezone.localdate()
        super().__init__(*args,**kwargs)
        self.fields['camp'].queryset=Camp.objects.filter(company=company).order_by('name','pk')
        self.fields['position'].queryset=Position.objects.filter(company=company).order_by('name','pk')
        self.initial.setdefault('camp',camp.pk)
        kind=self.data.get('kind',self.initial.get('kind','ARRIVAL'))
        suffix={'ARRIVAL':'заезда','DEPARTURE':'выезда','TRANSFER':'перевода'}.get(kind,'поездки')
        direct=allow_direct and str(self.data.get('direct_fact','')).lower() in {'1','on','true'}
        self.fields['date'].label=('Фактическая' if direct else 'Плановая')+' дата '+suffix
        employees = Employee.objects.filter(company=company).select_related('position')
        if kind == 'ARRIVAL':
            present_ids = present_stays(company, day).filter(person__employee_id__isnull=False).values('person__employee_id')
            employees = employees.exclude(personnel_card__dispatcher_removed_at__isnull=False, pk__in=present_ids)
        else:
            employees = employees.exclude(personnel_card__dispatcher_removed_at__isnull=False)
        self.lightweight=lightweight
        self.personal=bool(fixed_employee)
        self.camp=camp;self.company=company
        self.fields['target'].queryset=Camp.objects.filter(company=company,is_active=True)
        if lightweight:
            # The roster page keeps this form in its response context for the
            # optimistic-lock snapshot, but does not render it. Avoid loading
            # all current residents and active employees until the dispatcher
            # actually opens the movement screen.
            self.fields['employees'].queryset=Employee.objects.none()
            if not allow_direct:self.fields.pop('direct_fact')
            for field in self.fields.values():field.widget.attrs.setdefault('class','form-select' if isinstance(field.widget,forms.Select) else 'form-control')
            if 'direct_fact' in self.fields:self.fields['direct_fact'].widget.attrs['class']='form-check-input'
            return
        present=present_stays(company,day).filter(camp=camp).values('person__employee_id')
        # Keep present archived employees selectable for departure/transfer.
        # The browser switches the visible choices without clearing the form.
        from apps.resources.group_order import ordered
        self.fields['employees'].queryset=ordered(employees.filter(Q(is_active=True)|Q(pk__in=present)).select_related('position__planning_mapping__brigade__group'),group_path='position__planning_mapping__brigade__group',within=('position__name','last_name','first_name','pk'))
        self.fields['employees'].widget.attrs['data-present-employees']=','.join(str(pk) for pk in present.values_list('person__employee_id',flat=True) if pk)
        import json
        self.fields['employees'].widget.attrs['data-base-cities']=json.dumps([
            {'value':str(city.pk),'label':city.name}
            for city in BaseCity.objects.filter(company=company,is_active=True,merged_into__isnull=True).order_by('name','pk')
        ],ensure_ascii=False)
        departure_details={}
        for key,value in self.data.items():
            for prefix,field in (('departure_destination_','destination'),('base_city_','city'),('new_base_city_','new_city')):
                if key.startswith(prefix) and key[len(prefix):].isdigit():
                    departure_details.setdefault(key[len(prefix):],{})[field]=value
        self.fields['employees'].widget.attrs['data-departure-details']=json.dumps(departure_details,ensure_ascii=False)
        selected_values = self.initial.get('employees', [])
        if self.is_bound:
            selected_values = self.data.getlist('employees') if hasattr(self.data, 'getlist') else self.data.get('employees', [])
        if not isinstance(selected_values,(list,tuple,set)):selected_values=[selected_values]
        selected_ids=[]
        for value in selected_values:
            raw=getattr(value,'pk',value)
            if str(raw).isdigit():selected_ids.append(int(raw))
        employee_phones={str(pk):phone or '' for pk,phone in employees.filter(pk__in=selected_ids).values_list('pk','phone')}
        for key,value in self.data.items():
            if key.startswith('phone_') and key[6:].isdigit():employee_phones[key[6:]]=value
        self.fields['employees'].widget.attrs['data-employee-phones']=json.dumps(employee_phones,ensure_ascii=False)
        by_camp={}
        for camp_id,employee_id in present_stays(company,day).exclude(person__employee=None).values_list('camp_id','person__employee_id'):
            by_camp.setdefault(str(camp_id),[]).append(str(employee_id))
        self.fields['employees'].widget.attrs['data-present-by-camp']=json.dumps(by_camp)
        self.fields['employees'].widget.attrs['data-active-employees']=','.join(str(pk) for pk in Employee.objects.filter(company=company,is_active=True).values_list('pk',flat=True))
        self.fields['employees'].label_from_instance=lambda e:e.display_name+(' · '+e.display_position if e.display_position else '')+(' · № '+e.employee_number if e.employee_number else '')+(' · архивный, находится в местонахождении' if not e.is_active else '')
        if fixed_employee:
            self.initial['employees']=[fixed_employee]
            self.fields['employees'].queryset=self.fields['employees'].queryset.filter(pk=fixed_employee)
            self.fields['employees'].disabled=True
            self.fields['employees'].label='Сотрудник'
        if not allow_direct:self.fields.pop('direct_fact')
        for field in self.fields.values():field.widget.attrs.setdefault('class','form-select' if isinstance(field.widget,forms.Select) else 'form-control')
        if 'direct_fact' in self.fields:self.fields['direct_fact'].widget.attrs['class']='form-check-input'
    def clean(self):
        data=super().clean()
        manual=' '.join((data.get('new_position_name') or '').split());data['new_position_name']=manual
        if data.get('position') and manual:self.add_error('new_position_name','Выберите должность из списка или введите новую, но не оба варианта.')
        camp=data.get('camp') or self.camp
        employees=data.get('employees')
        if employees:
            if data.get('kind')=='ARRIVAL' and employees.filter(is_active=False).exists():
                self.add_error('employees','Для заезда выберите активных сотрудников.')
        if data.get('kind')=='TRANSFER' and not data.get('target'):self.add_error('target','Выберите местонахождение назначения.')
        return data


class MovementRecommendationForm(forms.Form):
    employees=forms.ModelMultipleChoiceField(label='Сотрудники',queryset=None,widget=RemoteEmployeeSelectMultiple(attrs={'size':6,'data-personnel-searchable':''}))
    camp=forms.ModelChoiceField(label='Местонахождение',queryset=None)
    planned_on=forms.DateField(label='Рекомендуемая дата',widget=forms.DateInput(format='%Y-%m-%d',attrs={'type':'date'}))
    def __init__(self,*args,company,day,kind,**kwargs):
        from apps.resources.models import Employee
        from .models import Camp
        super().__init__(*args,**kwargs);self.company=company;self.day=day;self.kind=kind
        self.fields['employees'].queryset=Employee.objects.filter(company=company,is_active=True).exclude(personnel_card__dispatcher_removed_at__isnull=False).select_related('position').order_by('last_name','first_name','middle_name','pk')
        self.fields['employees'].label_from_instance=lambda employee:employee.display_name+(' · '+str(employee.position) if employee.position_id else '')
        self.fields['camp'].queryset=Camp.objects.filter(company=company,is_active=True).order_by('name')
        self.initial.setdefault('planned_on',day)
        for field in self.fields.values():field.widget.attrs.setdefault('class','form-select' if isinstance(field.widget,forms.Select) else 'form-control')
    def clean_planned_on(self):
        value=self.cleaned_data['planned_on']
        if not self.day<=value<=self.day+timedelta(days=14):raise forms.ValidationError('Дата должна быть в пределах ближайших 14 дней.')
        return value


class MovementReviewForm(StyledModelForm):
    camp=forms.ModelChoiceField(label='Местонахождение',queryset=None,required=False,empty_label='Выберите местонахождение')
    departure_destination=forms.ChoiceField(label='Причина выезда',choices=[('REST','На межвахтовый отдых'),('DISMISSAL','Увольнение')],required=False)
    base_city_choice=forms.ModelChoiceField(label='Базовый город',queryset=BaseCity.objects.none(),required=False,empty_label='Выберите город')
    new_base_city=forms.CharField(label='Добавить новый базовый город',max_length=150,required=False,
        help_text='Если нужного города ещё нет в списке, введите его здесь — он сразу добавится в справочник.')
    class Meta:
        model=MovementReviewRequest
        fields=['employment_kind','planning_position_name','position_name','department_name','construction_object','departure_destination','movement_date','phone','birth_date','passport','request_number','travel_time','planned_hub_departure_date','planned_hub_departure_time','hub_transport','note']
        widgets={'movement_date':forms.DateInput(format='%Y-%m-%d',attrs={'type':'date'}),'travel_time':forms.TimeInput(format='%H:%M',attrs={'type':'time'}),
                 'birth_date':forms.DateInput(format='%Y-%m-%d',attrs={'type':'date'}),
                 'planned_hub_departure_date':forms.DateInput(format='%Y-%m-%d',attrs={'type':'date'}),'planned_hub_departure_time':forms.TimeInput(format='%H:%M',attrs={'type':'time'})}
    def __init__(self,*args,confirm=False,**kwargs):
        super().__init__(*args,**kwargs);self.confirm=confirm
        if not self.instance.phone:
            employee=self.instance.person.employee
            directory_phone=(employee.phone if employee else '') or self.instance.person.phone
            if directory_phone:self.initial['phone']=directory_phone
        self.fields['movement_date'].label='Дата заезда' if self.instance.kind=='ARRIVAL' else 'Плановая дата выезда из местонахождения'
        self.fields['travel_time'].label='Время прибытия' if self.instance.kind=='ARRIVAL' else 'Плановое время выезда из местонахождения'
        from apps.projects.models import ConstructionObject
        objects=ConstructionObject.objects.filter(company=self.instance.company).select_related('parent').order_by('name')
        self.fields['construction_object'].queryset=objects
        self.fields['construction_object'].label='Проект';self.fields['construction_object'].empty_label='Выберите проект'
        if self.instance.source=='EXCEL' and self.instance.site_object_id:
            self.initial['construction_object']=self.instance.site_object_id
        by_id={row.pk:row for row in objects}
        def object_label(row):
            names=[row.name];seen={row.pk};parent=row.parent_id
            while parent and parent not in seen and parent in by_id:
                seen.add(parent);names.append(by_id[parent].name);parent=by_id[parent].parent_id
            return ' → '.join(reversed(names))
        self.fields['construction_object'].label_from_instance=object_label
        from .models import Camp
        self.fields['camp'].queryset=Camp.objects.filter(company=self.instance.company,is_active=True).order_by('name','pk')
        self.initial['camp']=self.instance.to_camp_id if self.instance.kind=='ARRIVAL' else self.instance.from_camp_id
        cities=BaseCity.objects.filter(company=self.instance.company,is_active=True)
        current=base_cities.find(self.instance.company,self.instance.base_city) if self.instance.base_city else None
        if current:cities=BaseCity.objects.filter(company=self.instance.company).filter(Q(is_active=True)|Q(pk=current.pk))
        self.fields['base_city_choice'].queryset=cities.order_by('name')
        if current:self.initial['base_city_choice']=current.pk
        elif self.instance.base_city:self.initial['new_base_city']=self.instance.base_city
        self.fields['request_number'].disabled=True
        self.fields['request_number'].required=False
        self.fields['request_number'].help_text='Присваивается системой автоматически.'
        self.fields['travel_time'].required=False
        self.fields['planned_hub_departure_time'].required=False
        self.fields['planned_hub_departure_date'].help_text='Необязательно, если в поле «Местонахождение» выбрано «ОП Дудинка».'
        if self.instance.kind!='ARRIVAL':
            self.fields['employment_kind'].required=False
            self.fields['employment_kind'].widget=forms.HiddenInput()
        else:self.fields.pop('departure_destination')
        self.fields['planning_position_name'].group_heading='Сотрудник и привязка'
        self.fields['planning_position_name'].group_help='Проверьте должности, проект и обслуживающее местонахождение.'
        self.fields['base_city_choice'].group_heading='Контакты и заявка'
        self.fields['base_city_choice'].group_help='Город назначения, телефон и данные сотрудника. Номер заявки присваивается автоматически.'
        self.fields['movement_date'].group_heading='1. '+('Прибытие в ОП Дудинка' if self.instance.kind=='ARRIVAL' else 'Выезд из местонахождения')
        self.fields['movement_date'].group_help='Плановые дата и время первого участка маршрута.'
        self.fields['planned_hub_departure_date'].group_heading='2. Выезд из ОП Дудинка'
        self.fields['planned_hub_departure_date'].group_help='Плановые дата и время второго участка маршрута. Не требуются для местонахождения «ОП Дудинка».'
        self.fields['note'].group_heading='Комментарий'
        if self.instance.kind=='ARRIVAL':
            self.fields['movement_date'].label='Плановая дата прибытия в ОП Дудинка'
            self.fields['travel_time'].label='Плановое время прибытия в ОП Дудинка'
        self.order_fields(['employment_kind','planning_position_name','position_name','department_name','construction_object','camp','departure_destination',
            'base_city_choice','new_base_city','phone','birth_date','passport','request_number','movement_date','travel_time',
            'planned_hub_departure_date','planned_hub_departure_time','hub_transport','note'])
        if confirm:
            from .departure_workflow import is_dudinka_location
            camp_id=self.data.get('camp') if self.is_bound else self.initial.get('camp')
            selected_camp=self.fields['camp'].queryset.filter(pk=camp_id).first() if camp_id else None
            required=['planning_position_name','position_name','construction_object','camp','movement_date','phone']
            if not is_dudinka_location(selected_camp):required.extend(['planned_hub_departure_date','hub_transport'])
            if self.instance.kind=='ARRIVAL':required.append('employment_kind')
            if self.instance.kind=='DEPARTURE':required.append('departure_destination')
            for name in required:self.fields[name].required=True
    def clean(self):
        data=super().clean();new=' '.join((data.get('new_base_city') or '').split());selected=data.get('base_city_choice')
        if new and selected:self.add_error('new_base_city','Выберите город из списка или добавьте новый, но не оба варианта.')
        if new and base_cities.find(self.instance.company,new,active=False):
            self.add_error('new_base_city','Такой город находится в архиве. Восстановите его в справочнике базовых городов.')
        if self.confirm and not (new or selected):self.add_error('base_city_choice','Выберите базовый город или добавьте новый.')
        if data.get('movement_date') and data.get('planned_hub_departure_date') and data['planned_hub_departure_date']<data['movement_date']:
            self.add_error('planned_hub_departure_date','Выезд из ОП Дудинка не может быть запланирован раньше выезда из местонахождения.')
        obj,camp=data.get('construction_object'),data.get('camp')
        if obj and camp:
            from apps.projects.models import ConstructionObject
            ids={obj.pk};front={obj.pk};pairs=list(ConstructionObject.objects.filter(company=self.instance.company,project=obj.project).values_list('pk','parent_id'))
            while front:
                children={pk for pk,parent in pairs if parent in front};ids|=children;front=children
            if not camp.object_links.filter(company=self.instance.company,construction_object_id__in=ids).exists():self.add_error('camp','Выберите местонахождение выбранного проекта.')
        # Validate the camp against the selected site before normalizing the
        # parent/site pair for Model.clean(), including a manual site change.
        if self.instance.source=='EXCEL' and 'construction_object' in data:
            self.instance.site_object=obj
            data['construction_object']=project_for_site(obj)
        elif 'construction_object' in data and 'construction_object' in self.changed_data:
            # A dispatcher may switch to a different object. Keep an existing
            # narrower site when the parent selector was left unchanged.
            self.instance.site_object=obj
        data['new_base_city']=new
        return data


class MovementExcelSiteMappingForm(StyledModelForm):
    class Meta:
        model=MovementExcelSiteMapping
        fields=['source_site','construction_object','camp']
    def __init__(self,*args,company,**kwargs):
        super().__init__(*args,**kwargs);self.instance.company=company;self.company=company
        from apps.projects.models import ConstructionObject
        from .models import Camp
        object_rows=ConstructionObject.objects.filter(company=company).select_related('project','parent').order_by('project__name','name','pk')
        objects=list(object_rows);self.fields['construction_object'].queryset=object_rows
        by_id={row.pk:row for row in objects}
        def object_label(row):
            names=[row.name];parent_id=row.parent_id;seen={row.pk}
            while parent_id and parent_id not in seen and parent_id in by_id:
                seen.add(parent_id);parent=by_id[parent_id];names.append(parent.name);parent_id=parent.parent_id
            return f'{row.project.name} → {" → ".join(reversed(names))}'
        self.fields['construction_object'].label_from_instance=object_label
        current=self.instance.camp_id if self.instance.pk else None
        self.fields['camp'].queryset=Camp.objects.filter(company=company).filter(Q(is_active=True)|Q(pk=current)).order_by('name','pk')
        self.fields['source_site'].help_text='Введите название точно так, как оно указано в колонке «Участок» файла перевахты.'
    def clean_source_site(self):
        value=' '.join(self.cleaned_data['source_site'].split());normalized=MovementExcelSiteMapping.normalize(value)
        duplicate=MovementExcelSiteMapping.objects.filter(company=self.company,source_site_normalized=normalized).exclude(pk=self.instance.pk)
        if duplicate.exists():raise forms.ValidationError('Для этого участка соответствие уже настроено.')
        return value


class MovementExcelSiteBulkMappingForm(forms.Form):
    construction_object=forms.ModelChoiceField(label='Строительный объект',queryset=None)
    camp=forms.ModelChoiceField(label='Местонахождение',queryset=None)
    def __init__(self,*args,company,**kwargs):
        super().__init__(*args,**kwargs);self.company=company
        from apps.projects.models import ConstructionObject
        from .models import Camp
        object_rows=ConstructionObject.objects.filter(company=company).select_related('project','parent').order_by(
            'project__name','name','pk')
        objects=list(object_rows);self.fields['construction_object'].queryset=object_rows
        by_id={row.pk:row for row in objects}
        def object_label(row):
            names=[row.name];parent_id=row.parent_id;seen={row.pk}
            while parent_id and parent_id not in seen and parent_id in by_id:
                seen.add(parent_id);parent=by_id[parent_id];names.append(parent.name);parent_id=parent.parent_id
            return f'{row.project.name} → {" → ".join(reversed(names))}'
        self.fields['construction_object'].label_from_instance=object_label
        self.fields['camp'].queryset=Camp.objects.filter(company=company,is_active=True).order_by('name','pk')
        for field in self.fields.values():field.widget.attrs['class']='form-select'
    def clean(self):
        data=super().clean();obj=data.get('construction_object');camp=data.get('camp')
        if obj and camp:
            probe=MovementExcelSiteMapping(company=self.company,source_site='Массовая привязка',
                construction_object=obj,camp=camp)
            try:probe.clean()
            except forms.ValidationError as exc:
                for field,messages in getattr(exc,'error_dict',{}).items():
                    for message in messages:self.add_error(field if field in self.fields else None,message)
        return data


class PersonScheduleForm(forms.Form):
    version=forms.CharField(widget=forms.HiddenInput)
    slot=forms.ModelChoiceField(label='Использовать строку существующей таблицы',queryset=StaffingSlot.objects.none(),required=False)
    pattern=forms.ModelChoiceField(label='График',queryset=None,required=False)
    on_days=forms.IntegerField(label='Новый цикл · дней на вахте',min_value=1,max_value=365,required=False,help_text='Оставьте пустым, чтобы использовать цикл выбранного графика.')
    off_days=forms.IntegerField(label='Новый цикл · дней отдыха',min_value=1,max_value=365,required=False)
    hours=forms.DecimalField(label='Часов в рабочий день нового цикла',min_value=0,max_value=24,decimal_places=2,max_digits=4,required=False,help_text='Если не указаны, сохраняется обычная продолжительность рабочего дня выбранного графика.')
    start=forms.DateField(label='Изменить дни с',required=False,widget=forms.DateInput(format='%Y-%m-%d',attrs={'type':'date'}))
    end=forms.DateField(label='По',required=False,widget=forms.DateInput(format='%Y-%m-%d',attrs={'type':'date'}))
    code=forms.CharField(label='Часы или МВ / МО / В / ДП. Пусто — вернуть график',required=False,max_length=10)
    def __init__(self,*args,person,**kwargs):
        from .models import ShiftPattern
        from .housing import schedule_slot
        super().__init__(*args,**kwargs)
        self.fields['slot'].queryset=person.assignments.filter(company=person.company,cancelled_at=None).select_related('group__board')
        self.fields['slot'].label_from_instance=lambda s:f'{s.group.board.name} · {s.group.position}'
        self.fields['pattern'].queryset=ShiftPattern.objects.filter(company=person.company).select_related('board')
        self.fields['pattern'].empty_label='Без личного графика — вахтовый цикл из ЗУП, если задан'
        self.fields['pattern'].label_from_instance=lambda p:f'{p.board.name} · {p}'
        from .housing import schedule_snapshot
        self.initial['version']=schedule_snapshot(person)
        slot=schedule_slot(person)
        if slot:self.initial.update(slot=slot.pk,pattern=slot.pattern_id)
        from .rotation_calendar import description
        from django.utils import timezone
        self.fields['pattern'].help_text=description(slot,timezone.localdate(),person=person)+' Личный график имеет приоритет. Без него используется вахтовый цикл из ЗУП, например 60х30. Фактический заезд начинает вахту, выезд на МО — отдых; перевод между местонахождениями сохраняет цикл.'
        for f in self.fields.values():f.widget.attrs['class']='form-select' if isinstance(f.widget,forms.Select) else 'form-control'
    def clean(self):
        data=super().clean();start,end=data.get('start'),data.get('end')
        if bool(data.get('on_days'))!=bool(data.get('off_days')):raise forms.ValidationError('Укажите обе длительности нового цикла: вахту и отдых.')
        if bool(start)!=bool(end):raise forms.ValidationError('Укажите обе границы периода.')
        if start and end:
            check=CalendarForm({'start':start,'end':end,'code':data.get('code','')})
            if not check.is_valid():raise forms.ValidationError(check.errors.as_text())
            data['code']=check.cleaned_data['code']
        return data


class ZupScheduleChangeForm(forms.Form):
    schedule=forms.ModelChoiceField(label='Новый график из ЗУП',queryset=ZupWorkSchedule.objects.none(),empty_label='Выберите график')
    def __init__(self,*args,person,**kwargs):
        super().__init__(*args,**kwargs);self.person=person
        self.fields['schedule'].queryset=ZupWorkSchedule.objects.filter(company=person.company,is_active=True).order_by('name','pk')
        self.fields['schedule'].widget.attrs['class']='form-select'
        current=((person.employee.zup_card or {}).get('schedule') or '').strip() if person.employee_id else ''
        self.fields['schedule'].help_text='Сейчас в ЗУП: '+(current or 'не указан')+'. После сохранения график изменится в портале только при следующей синхронизации из ЗУП.'
