"""Company access profiles, materialized for existing permission and task queries."""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models.signals import post_save, m2m_changed, pre_save
from django.dispatch import receiver
from django.shortcuts import get_object_or_404, redirect, render
from core.permissions import require_roles, ASSIGNABLE_ROLES
from core.fixture_loading import is_loading_fixture
from .models import AccessGroup, User


def apply_group(user):
    group = user.access_group
    if group is None:
        return
    if user.company_id != group.company_id or user.is_superuser or user.is_staff:
        raise ValidationError('Группа доступна только обычным пользователям своей компании.')
    previous_role=user.role_id
    User.objects.filter(pk=user.pk).update(role_id=group.role_id)
    user.role_id = group.role_id
    user.assigned_objects.set(group.assigned_objects.all())
    user.production_additional_objects.set(group.production_additional_objects.all())
    if previous_role!=group.role_id:
        from .approval_role_sync import schedule_sync
        schedule_sync(user.company_id)


@receiver(pre_save, sender=User)
def validate_user_group(sender, instance, raw=False, **kwargs):
    if raw:return
    if instance.access_group_id:
        group = instance.access_group
        if group.company_id != instance.company_id or instance.is_superuser or instance.is_staff:
            raise ValidationError('Нельзя назначить эту группу пользователю.')
        instance.role_id = group.role_id


@receiver(post_save, sender=User)
def sync_user_group(sender, instance, raw=False, **kwargs):
    if raw:return
    if instance.access_group_id:
        apply_group(instance)


@receiver(post_save, sender=AccessGroup)
def sync_group_role(sender, instance, raw=False, **kwargs):
    if raw:return
    for user in instance.members.all():
        apply_group(user)


@receiver(m2m_changed, sender=AccessGroup.production_additional_objects.through)
@receiver(m2m_changed, sender=AccessGroup.assigned_objects.through)
@receiver(m2m_changed, sender=AccessGroup.assigned_camps.through)
def sync_group_objects(sender, instance, action, reverse, pk_set, **kwargs):
    if is_loading_fixture():return
    if reverse:
        if action.startswith('pre_'):
            raise ValidationError('Изменяйте объекты через группу доступа.')
        return
    if action == 'pre_add':
        if sender is AccessGroup.assigned_camps.through:
            from apps.personnel.models import Camp
            invalid=Camp.objects.filter(pk__in=pk_set).exclude(company_id=instance.company_id).exists()
            message='Нельзя назначить местонахождение другой компании.'
        else:
            from apps.projects.models import ConstructionObject
            invalid=ConstructionObject.objects.filter(pk__in=pk_set).exclude(company_id=instance.company_id).exists()
            message='Нельзя назначить объект другой компании.'
        if invalid:raise ValidationError(message)
    if action in {'post_add', 'post_remove', 'post_clear'}:
        for user in instance.members.all():
            apply_group(user)


class GroupForm(forms.ModelForm):
    members = forms.ModelMultipleChoiceField(queryset=User.objects.none(), required=False, label='Участники группы')

    class Meta:
        model = AccessGroup
        fields = ['name', 'role', 'assigned_objects', 'production_additional_objects', 'assigned_camps', 'ad_group_dn']

    def __init__(self, *args, company, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.company = company
        self.fields['role'].queryset = self.fields['role'].queryset.filter(code__in=ASSIGNABLE_ROLES - {'ADMIN'})
        commandant_id=self.fields['role'].queryset.filter(code='COMMANDANT').values_list('pk',flat=True).first()
        if commandant_id:self.fields['role'].widget.attrs['data-commandant-role']=str(commandant_id)
        self.fields['assigned_objects'].queryset = self.fields['assigned_objects'].queryset.filter(company=company)
        self.fields['production_additional_objects'].queryset = self.fields['assigned_objects'].queryset
        self.fields['assigned_camps'].queryset = self.fields['assigned_camps'].queryset.filter(company=company).order_by('name','pk')
        self.fields['members'].queryset = User.objects.filter(company=company, is_superuser=False, is_staff=False).exclude(role__code='ADMIN')
        if self.instance.pk:
            self.initial['members'] = self.instance.members.values_list('pk', flat=True)
        self.fields['role'].label='Роль участников'
        self.fields['assigned_objects'].label='Основные объекты · с ежедневными заданиями'
        self.fields['assigned_objects'].help_text='По этим объектам диспетчер заполняет факт и получает ежедневные задания. Для других ролей — обычная область доступа.'
        self.fields['production_additional_objects'].help_text='Для диспетчеров производства и всех направлений: можно просматривать и изменять факт, сотрудников, связи и акты, но ежедневные задания по этим объектам не создаются. Основные объекты уже доступны; повторять их не нужно.'
        self.fields['assigned_camps'].label='Местонахождения коменданта'
        self.fields['assigned_camps'].help_text='Обязательно для роли «Комендант участка». Участники группы увидят проживание, вагоны, места, историю и отчёты только по выбранным местонахождениям.'
        self.fields['assigned_objects'].queryset=self.fields['assigned_objects'].queryset.select_related('project','parent').order_by('project__name','parent_id','name','pk')
        self.fields['assigned_objects'].label_from_instance=lambda obj:obj.project.name+' / '+(obj.parent.name+' → ' if obj.parent_id else '')+obj.name
        self.fields['production_additional_objects'].queryset=self.fields['assigned_objects'].queryset
        self.fields['production_additional_objects'].label_from_instance=self.fields['assigned_objects'].label_from_instance
        self.fields['members'].label_from_instance=lambda user:user.full_name+' · '+user.username
        self.fields['ad_group_dn'].label='Полный DN группы AD'
        self.fields['ad_group_dn'].help_text='Необязательно. Можно найти группу через поиск ниже или указать DN вручную.'
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field.widget,forms.Select) else 'form-control'

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        if AccessGroup.objects.filter(company=self.instance.company, name=name).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError('Группа с таким названием уже существует.')
        return name

    def clean_ad_group_dn(self):
        dn = self.cleaned_data['ad_group_dn'].strip()
        if dn and (not dn.lower().startswith('cn=') or ',dc=' not in dn.lower() or '\x00' in dn):
            raise forms.ValidationError('Укажите полный DN: CN=Группа,OU=...,DC=...,DC=...')
        if dn and AccessGroup.objects.filter(ad_group_dn__iexact=dn).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError('Эта группа AD уже связана с группой доступа.')
        return dn

    def clean(self):
        data=super().clean();role=data.get('role');camps=data.get('assigned_camps')
        if role and role.code=='COMMANDANT' and camps is not None and not camps.exists():
            self.add_error('assigned_camps','Выберите хотя бы одно местонахождение для коменданта.')
        return data


@login_required
def groups(request, pk=None):
    require_roles(request.user, {'ADMIN'})
    group = get_object_or_404(AccessGroup, pk=pk, company=request.user.company) if pk else AccessGroup(company=request.user.company)
    form = GroupForm(request.POST or None, company=request.user.company, instance=group)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            group = form.save()
            selected = form.cleaned_data['members']
            # Removing a group also removes the rights inherited from it.
            for user in group.members.exclude(pk__in=selected.values('pk')):
                user.access_group = None
                user.access_group_from_ad = False
                user.role = None
                user.save(update_fields=['access_group', 'access_group_from_ad', 'role'])
                user.assigned_objects.clear()
                user.production_additional_objects.clear()
            for user in selected:
                if user.access_group_id != group.pk:
                    user.access_group_from_ad = False
                user.access_group = group
                user.save(update_fields=['access_group', 'access_group_from_ad', 'role'])
        messages.success(request, 'Группа и права участников обновлены.')
        return redirect('accounts:access_groups')
    from django.db.models import Count,Q
    from django.db import connection
    from django.core.paginator import Paginator
    from .models import Role
    import re
    query=AccessGroup.objects.filter(company=request.user.company)
    stats={'total':query.count(),'ad':query.exclude(ad_group_dn='').count(),'members':User.objects.filter(company=request.user.company,access_group__isnull=False).count()}
    search=request.GET.get('q','').strip()[:150];role=request.GET.get('role','');ad=request.GET.get('ad','')
    if search:
        lookup='iregex' if connection.vendor=='sqlite' else 'icontains';value=re.escape(search) if lookup=='iregex' else search
        query=query.filter(Q(**{'name__'+lookup:value})|Q(**{'role__name__'+lookup:value})|Q(ad_group_dn__icontains=search))
    if role.isdigit():query=query.filter(role_id=role)
    if ad=='linked':query=query.exclude(ad_group_dn='')
    if ad=='manual':query=query.filter(ad_group_dn='')
    query=query.select_related('role').prefetch_related('assigned_objects','production_additional_objects','assigned_camps').annotate(member_count=Count('members',distinct=True)).order_by('name','pk')
    page=Paginator(query,30).get_page(request.GET.get('page'))
    limited={'PLANNER','FOREMAN','DISPATCHER','PERSONNEL_DISPATCHER','MECHANIZATION_DISPATCHER','TRANSPORT_DISPATCHER','ALL_FACT_DISPATCHER','FUEL_WAREHOUSE','COMMANDANT'}
    for row in page:
        row.scope_limited=row.role.code in limited
        row.scope_empty=(not row.assigned_camps.all()) if row.role.code=='COMMANDANT' else row.scope_limited and not row.assigned_objects.all()
        row.ad_label=row.ad_group_dn.split(',')[0].removeprefix('CN=').removeprefix('cn=')
    params=request.GET.copy();params.pop('page',None)
    return render(request,'accounts/access_groups.html',{'form':form,'editing':bool(pk),'edited_group':group,'groups':page.object_list,'page':page,'stats':stats,'q':search,'role_filter':role,'ad_filter':ad,'filter_query':params.urlencode(),'roles':Role.objects.filter(code__in=ASSIGNABLE_ROLES-{'ADMIN'}),'editor_open':bool(pk or request.method=='POST' or request.GET.get('create')=='1')})


def map_directory_group(user, identity):
    """Called only after a verified AD bind; multiple matches fail closed."""
    dns = {dn.casefold() for dn in identity.get('group_dns', [])}
    # LDAP DNs are case insensitive, SQL comparisons may not be.
    matches = [group for group in AccessGroup.objects.exclude(ad_group_dn='') if group.ad_group_dn.casefold() in dns]
    if len(matches) > 1:
        raise PermissionDenied('Несколько групп доступа AD. Обратитесь к администратору.')
    if not matches:
        if user.access_group_from_ad:
            user.access_group = None
            user.access_group_from_ad = False
            user.role = None
            user.save(update_fields=['access_group', 'access_group_from_ad', 'role'])
            user.assigned_objects.clear()
            user.production_additional_objects.clear()
        return
    group = matches[0]
    if user.is_superuser or user.is_staff or (user.role_id and user.role.code == 'ADMIN'):
        raise PermissionDenied
    if user.company_id and user.company_id != group.company_id:
        raise PermissionDenied
    user.company = group.company
    user.access_group = group
    user.access_group_from_ad = True
    user.role_id = group.role_id
    user.save(update_fields=['company', 'access_group', 'access_group_from_ad', 'role'])


@receiver(pre_save, sender=AccessGroup)
def protect_group(sender, instance, raw=False, **kwargs):
    if raw:return
    if instance.role.code == 'ADMIN':
        raise ValidationError('Права администратора назначаются индивидуально.')
    if instance.pk:
        old = AccessGroup.objects.get(pk=instance.pk)
        if old.company_id != instance.company_id:
            raise ValidationError('Компания группы не может быть изменена.')
