from django import forms
from django.contrib.auth.forms import UserCreationForm, AuthenticationForm
from django.utils.translation import gettext_lazy as _

from .models import User, Role, AccessGroup


class UserSettingsForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ('last_name', 'first_name', 'email', 'phone')
        labels = {'last_name': 'Фамилия', 'first_name': 'Имя', 'email': 'Email', 'phone': 'Телефон'}
        widgets = {
            name: forms.TextInput(attrs={'class': 'form-control'})
            for name in ('last_name', 'first_name', 'phone')
        }
        widgets['email'] = forms.EmailInput(attrs={'class': 'form-control'})


class UserRegistrationForm(UserCreationForm):
    email = forms.EmailField(
        required=True,
        label=_('Email'),
        widget=forms.EmailInput(attrs={'class': 'form-control'})
    )
    first_name = forms.CharField(
        required=True,
        label=_('Имя'),
        widget=forms.TextInput(attrs={'class': 'form-control'})
    )
    last_name = forms.CharField(
        required=True,
        label=_('Фамилия'),
        widget=forms.TextInput(attrs={'class': 'form-control'})
    )

    class Meta:
        model = User
        fields = ('username', 'email', 'first_name', 'last_name', 'password1', 'password2')
        widgets = {
            'username': forms.TextInput(attrs={'class': 'form-control'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['password1'].widget.attrs.update({'class': 'form-control'})
        self.fields['password2'].widget.attrs.update({'class': 'form-control'})


class UserLoginForm(AuthenticationForm):
    auth_source = forms.ChoiceField(label='Способ входа', choices=[('local','Локальная учетная запись')], widget=forms.Select(attrs={'class':'form-select'}))

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        from django.conf import settings
        if settings.LDAP_ENABLED:
            self.fields['auth_source'].choices = [
                ('ldap', 'Корпоративная учетная запись AD'),
                ('local', 'Локальная учетная запись'),
            ]
            self.fields['auth_source'].initial = 'ldap'
        else:
            self.fields['auth_source'].initial = 'local'
            self.fields['auth_source'].widget=forms.HiddenInput()
            self.fields['auth_source'].required=False

    username = forms.CharField(
        label=_('Имя пользователя'),
        widget=forms.TextInput(attrs={'class': 'form-control', 'autofocus': True, 'autocomplete': 'username'})
    )
    password = forms.CharField(
        label=_('Пароль'),
        strip=False,
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'autocomplete': 'current-password'})
    )


class CompanyUserAccessForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ('first_name', 'last_name', 'email', 'phone', 'position', 'timesheet_employee',
            'access_groups', 'role', 'assigned_objects', 'production_additional_objects', 'is_active')

    def __init__(self, *args, company, **kwargs):
        source = args[0] if args else kwargs.get('data')
        if source is not None and 'access_group' in source and 'access_groups' not in source:
            data = source.copy()
            if hasattr(data, 'setlist'):
                data.setlist('access_groups', data.getlist('access_group'))
            else:
                data['access_groups'] = [data.get('access_group')]
            if args:
                args = (data, *args[1:])
            else:
                kwargs['data'] = data
        super().__init__(*args, **kwargs)
        from core.permissions import ASSIGNABLE_ROLES
        from apps.projects.models import ConstructionObject
        from apps.resources.models import Employee
        self.instance.company = company
        if self.instance.archived_at:
            self.fields['is_active'].disabled = True
            self.fields['is_active'].help_text = 'Пользователь в архиве. Сначала восстановите его из архива.'
        self.fields['access_groups'].queryset = self.fields['access_groups'].queryset.filter(company=company)
        self.fields['access_groups'].help_text = 'Можно выбрать несколько групп. Роли и объекты будут объединены.'
        self.fields['role'].required = False
        self.fields['role'].queryset = self.fields['role'].queryset.filter(code__in=ASSIGNABLE_ROLES)
        self.fields['assigned_objects'].queryset = ConstructionObject.objects.filter(company=company)
        self.fields['production_additional_objects'].queryset = ConstructionObject.objects.filter(company=company)
        self.fields['timesheet_employee'].queryset = Employee.objects.filter(
            company=company, is_active=True).order_by('last_name', 'first_name', 'middle_name', 'pk')
        self.fields['timesheet_employee'].required = False
        self.fields['timesheet_employee'].help_text = (
            'Нужен для согласований по фактической явке: при запуске маршрута пользователь доступен, '
            'если связанный сотрудник отмечен в загруженном табеле ЗУП за предыдущий день.'
        )
        self.fields['assigned_objects'].help_text = 'Планировщик видит и редактирует ГПР, СМГ и плановые данные только по назначенным объектам; без назначений доступа к объектным планам нет. Мастер и диспетчер видят и вводят факты только на назначенных объектах. Диспетчеру ежедневно создаются задания за вчера по каждому назначенному объекту.'
        for field in self.fields.values():
            if not isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs['class'] = 'form-control'
        from .access_presentation import configure_access
        configure_access(self, company, 'assigned_objects')
        self.fields['is_active'].label = 'Разрешить вход в портал'

    def clean(self):
        data = super().clean()
        self.instance.access_group_from_ad = False
        groups = data.get('access_groups')
        if groups and groups.exists():
            if self.instance.is_superuser or self.instance.is_staff or (self.instance.role_id and self.instance.role.code == 'ADMIN'):
                self.add_error('access_groups', 'Администратор управляется индивидуально.')
            ordered = groups.order_by('pk')
            primary = ordered.first()
            data['role'] = primary.role
            self.instance.access_group = primary
            from apps.projects.models import ConstructionObject
            data['assigned_objects'] = ConstructionObject.objects.filter(accessgroup__in=groups).distinct()
            data['production_additional_objects'] = ConstructionObject.objects.filter(production_view_groups__in=groups).distinct()
            self.instance.access_group_from_ad = False
        elif not data.get('role'):
            self.add_error('role', 'Выберите роль или группу доступа.')
        else:
            self.instance.access_group = None
            self.instance._preserve_individual_access = True
        if self.instance.archived_at and data.get('role') and data['role'].code == 'ADMIN':
            self.add_error('role', 'Сначала восстановите пользователя из архива, затем назначайте права администратора.')
        return data


class CompanyUserCreateForm(CompanyUserAccessForm, UserCreationForm):
    class Meta(CompanyUserAccessForm.Meta):
        fields = ('username', *CompanyUserAccessForm.Meta.fields, 'password1', 'password2')


class UserFilterForm(forms.Form):
    q = forms.CharField(label='Поиск', required=False, max_length=200, widget=forms.TextInput(attrs={'placeholder': 'ФИО, логин, email или должность'}))
    role = forms.ModelChoiceField(label='Роль', queryset=Role.objects.none(), required=False, empty_label='Все роли')
    access_group = forms.ModelChoiceField(label='Группа доступа', queryset=AccessGroup.objects.none(), required=False, empty_label='Все группы')
    auth_source = forms.ChoiceField(label='Источник входа', required=False, choices=[('', 'Все'), ('LOCAL', 'Локальный'), ('LDAP', 'Active Directory')])
    active = forms.ChoiceField(label='Активность', required=False, choices=[('', 'Все'), ('yes', 'Активные'), ('no', 'Отключённые')])
    unassigned = forms.BooleanField(label='Без назначенной роли', required=False)

    def __init__(self, *args, company, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['role'].queryset = Role.objects.all()
        self.fields['access_group'].queryset = AccessGroup.objects.filter(company=company)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-check-input' if isinstance(field.widget, forms.CheckboxInput) else 'form-control'
