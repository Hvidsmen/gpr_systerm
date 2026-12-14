from datetime import time

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.models import BaseTimestampedModel


class Company(BaseTimestampedModel):
    name = models.CharField(_('название'), max_length=255)
    inn = models.CharField(_('ИНН'), max_length=12, unique=True, blank=True, null=True)
    is_active = models.BooleanField(_('активна'), default=True)

    class Meta:
        verbose_name = _('компания')
        verbose_name_plural = _('компании')
        ordering = ['name']

    def __str__(self):
        return self.name


class Role(BaseTimestampedModel):
    code = models.CharField(_('код роли'), max_length=50, unique=True)
    name = models.CharField(_('название'), max_length=100)
    description = models.TextField(_('описание'), blank=True)

    class Meta:
        verbose_name = _('роль')
        verbose_name_plural = _('роли')
        ordering = ['name']

    def __str__(self):
        return self.name


class AccessGroup(BaseTimestampedModel):
    company = models.ForeignKey(Company, on_delete=models.CASCADE)
    name = models.CharField('Название группы', max_length=150)
    role = models.ForeignKey(Role, on_delete=models.PROTECT, verbose_name='Роль')
    assigned_objects = models.ManyToManyField('projects.ConstructionObject', blank=True, verbose_name='Объекты')
    production_additional_objects = models.ManyToManyField('projects.ConstructionObject', blank=True, related_name='production_view_groups', verbose_name='Производство: дополнительные объекты без ежедневных заданий')
    assigned_camps = models.ManyToManyField('personnel.Camp', blank=True, related_name='commandant_access_groups', verbose_name='Местонахождения коменданта')
    ad_group_dn = models.CharField('DN группы AD', max_length=1024, blank=True, help_text='Полный distinguishedName группы AD. Пусто — только ручное назначение.')

    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(fields=['company', 'name'], name='unique_access_group_name')]

    def __str__(self):
        return self.name


class User(AbstractUser):
    access_group = models.ForeignKey(AccessGroup, null=True, blank=True, on_delete=models.PROTECT, related_name='members', verbose_name='Группа доступа')
    access_groups = models.ManyToManyField(
        AccessGroup, blank=True, related_name='access_members',
        verbose_name='Группы доступа',
    )
    access_group_from_ad = models.BooleanField(default=False, editable=False)

    ldap_login = models.CharField('Логин Windows',max_length=150,blank=True,editable=False)

    auth_source = models.CharField('Источник входа', max_length=5, default='LOCAL', choices=[('LOCAL','Локальный'),('LDAP','Active Directory')], editable=False)
    ldap_guid = models.UUIDField('Идентификатор AD', unique=True, null=True, blank=True, editable=False)
    company = models.ForeignKey(
        Company, on_delete=models.CASCADE,
        related_name='users', verbose_name=_('компания'),
        null=True, blank=True
    )
    timesheet_employee = models.OneToOneField(
        'resources.Employee', on_delete=models.PROTECT,
        related_name='portal_user', verbose_name='Сотрудник по табелю',
        null=True, blank=True,
        help_text='Связывает учётную запись с сотрудником табеля ЗУП для выбора доступных согласующих.',
    )
    role = models.ForeignKey(
        Role, on_delete=models.SET_NULL,
        related_name='users', verbose_name=_('роль'),
        null=True, blank=True
    )
    assigned_objects = models.ManyToManyField(
        'projects.ConstructionObject', blank=True, related_name='assigned_users',
        verbose_name=_('назначенные строительные объекты'),
    )
    production_additional_objects = models.ManyToManyField(
        'projects.ConstructionObject', blank=True, related_name='production_viewers',
        verbose_name='Производство: дополнительные объекты без ежедневных заданий',
    )
    position = models.CharField(_('должность'), max_length=100, blank=True)
    phone = models.CharField(_('телефон'), max_length=20, blank=True)
    last_seen_at = models.DateTimeField('Последняя активность', null=True, blank=True, db_index=True, editable=False)
    archived_at = models.DateTimeField('В архиве с', null=True, blank=True, editable=False)
    archive_was_active = models.BooleanField(default=False, editable=False)

    def save(self, *args, **kwargs):
        # Only the archive service changes archive state; stale edit forms must not undo it.
        if self.pk:
            archive = type(self).objects.filter(pk=self.pk).values('archived_at', 'archive_was_active').first()
            if archive:
                self.archived_at = archive['archived_at']
                self.archive_was_active = archive['archive_was_active']
        if self.archived_at:
            self.is_active = False
            if kwargs.get('update_fields') is not None:
                kwargs['update_fields'] = set(kwargs['update_fields']) | {'is_active'}
        return super().save(*args, **kwargs)

    class Meta:
        verbose_name = _('пользователь')
        verbose_name_plural = _('пользователи')
        ordering = ['last_name', 'first_name']

    def __str__(self):
        return f"{self.last_name} {self.first_name}" if self.last_name else self.username

    @property
    def full_name(self):
        return f"{self.last_name} {self.first_name}".strip() or self.username

    @property
    def login_display(self):
        return (self.ldap_login or 'Логин Windows уточняется') if self.auth_source=='LDAP' else self.username

    def has_role(self, role_code):
        if role_code == 'ADMIN' and self.is_superuser:
            return True
        if self.role and self.role.code == role_code:
            return True
        return bool(self.pk and self.access_groups.filter(role__code=role_code).exists())

    def is_admin(self):
        return self.has_role('ADMIN')

    def is_planner(self):
        return self.has_role('PLANNER')

    def is_manager(self):
        return self.has_role('MANAGER')

    def is_foreman(self):
        return self.has_role('FOREMAN')


class ApprovalAssignment(BaseTimestampedModel):
    """The portal user responsible for an approval stage in an optional scope."""
    PROCESS_CHOICES = [
        ('MOVEMENT', 'Заявки на заезд и выезд'),
        ('RECRUITMENT', 'Заявки на подбор персонала'),
        ('GPR', 'ГПР'),
        ('SMG', 'СМГ'),
    ]
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='approval_assignments')
    process = models.CharField('Процесс', max_length=20, choices=PROCESS_CHOICES)
    stage_code = models.CharField('Код этапа', max_length=50)
    construction_object = models.ForeignKey('projects.ConstructionObject', null=True, blank=True,
        on_delete=models.PROTECT, related_name='approval_assignments', verbose_name='Строительный объект')
    camp = models.ForeignKey('personnel.Camp', null=True, blank=True, on_delete=models.PROTECT,
        related_name='approval_assignments', verbose_name='Местонахождение')
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name='approval_assignments', verbose_name='Согласующий')
    is_default = models.BooleanField('По умолчанию', default=False,
        help_text='Автоматически выбирается при запуске маршрута.')
    is_active = models.BooleanField('Действует', default=True)
    changed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['process', 'stage_code', 'construction_object_id', 'camp_id', '-is_default', 'pk']
        constraints = [
            models.UniqueConstraint(fields=['company','process','stage_code','user'], condition=models.Q(construction_object__isnull=True,camp__isnull=True), name='unique_global_approval_assignee'),
            models.UniqueConstraint(fields=['company','process','stage_code','construction_object','user'], condition=models.Q(construction_object__isnull=False,camp__isnull=True), name='unique_object_approval_assignee'),
            models.UniqueConstraint(fields=['company','process','stage_code','camp','user'], condition=models.Q(construction_object__isnull=True,camp__isnull=False), name='unique_camp_approval_assignee'),
            models.UniqueConstraint(fields=['company','process','stage_code','construction_object','camp','user'], condition=models.Q(construction_object__isnull=False,camp__isnull=False), name='unique_object_camp_approval_assignee'),
        ]

    def __str__(self):
        scope=' · '.join(str(value) for value in (self.construction_object,self.camp) if value) or 'все объекты и местонахождения'
        return f'{self.get_process_display()} · {self.stage_code} · {scope}: {self.user}'


class ApprovalAssignmentChange(models.Model):
    assignment = models.ForeignKey(ApprovalAssignment, on_delete=models.CASCADE, related_name='history')
    previous_user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    new_user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    changed_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    reason = models.TextField('Причина замены', blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']


class ApprovalObserver(BaseTimestampedModel):
    """Company-wide informational recipient for every approval stage."""
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='approval_observers')
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='approval_observer_memberships', verbose_name='Наблюдатель')
    added_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['user__last_name', 'user__first_name', 'user__username']
        constraints = [models.UniqueConstraint(fields=['company', 'user'], name='unique_company_approval_observer')]

    def __str__(self):
        return f'{self.company}: {self.user}'


class ApprovalNotice(models.Model):
    STATUS_CHOICES = [('PENDING', 'Ожидает отправки'), ('SENT', 'Отправлено'), ('FAILED', 'Ошибка')]
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='approval_notices')
    process = models.CharField(max_length=20, choices=ApprovalAssignment.PROCESS_CHOICES)
    stage_code = models.CharField(max_length=50)
    task_id = models.PositiveBigIntegerField(db_index=True)
    intended_user = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='intended_approval_notices')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='PENDING')
    intended_email = models.EmailField(blank=True)
    delivered_to = models.JSONField(default=list, blank=True)
    delivery_backend = models.CharField(max_length=12, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    invalidated_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [models.UniqueConstraint(fields=['company', 'process', 'stage_code', 'task_id', 'intended_user'], name='unique_approval_notice')]


class ApprovalRouteTemplate(BaseTimestampedModel):
    """Editable company template. A launched document receives its own snapshot."""
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='approval_route_templates')
    process = models.CharField('Процесс', max_length=20, choices=ApprovalAssignment.PROCESS_CHOICES)
    name = models.CharField('Название', max_length=200)
    is_active = models.BooleanField('Действует', default=True)
    changed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['process', 'pk']
        constraints = [models.UniqueConstraint(fields=['company', 'process'], condition=models.Q(is_active=True),
            name='unique_active_approval_route_template')]

    def __str__(self):
        return f'{self.get_process_display()} · {self.name}'


class ApprovalStageTemplate(BaseTimestampedModel):
    LAUNCH_CHOICES = [('SEQUENTIAL', 'Последовательно'), ('PARALLEL', 'Параллельно')]
    DECISION_CHOICES = [('ANY', 'Достаточно одного решения'), ('ALL', 'Должны согласовать все'),
                        ('LEAD_ONE', 'Обязательный + один из остальных')]
    route = models.ForeignKey(ApprovalRouteTemplate, on_delete=models.CASCADE, related_name='stages')
    code = models.CharField('Код', max_length=50)
    name = models.CharField('Название', max_length=200)
    position = models.PositiveIntegerField('Порядок', default=100)
    launch_mode = models.CharField('Запуск', max_length=12, choices=LAUNCH_CHOICES, default='SEQUENTIAL')
    parallel_group = models.CharField('Группа параллельного запуска', max_length=50, blank=True)
    lead_user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                                  related_name='+', verbose_name='Обязательный согласующий')
    decision_rule = models.CharField('Правило решения', max_length=8, choices=DECISION_CHOICES, default='ANY')
    is_required = models.BooleanField('Обязательный этап', default=True)
    is_active = models.BooleanField('Действует', default=True)
    construction_object = models.ForeignKey('projects.ConstructionObject', null=True, blank=True,
        on_delete=models.PROTECT, related_name='approval_stage_templates', verbose_name='Строительный объект')
    camp = models.ForeignKey('personnel.Camp', null=True, blank=True, on_delete=models.PROTECT,
        related_name='approval_stage_templates', verbose_name='Местонахождение')
    position_groups = models.ManyToManyField('resources.BrigadeGroup', blank=True,
        related_name='approval_stage_templates', verbose_name='Группы должностей')
    include_ungrouped = models.BooleanField('Без группы', default=False)
    sla_hours = models.PositiveIntegerField('Срок решения, часов', null=True, blank=True)

    class Meta:
        ordering = ['position', 'pk']
        constraints = [models.UniqueConstraint(fields=['route', 'code'], name='unique_approval_template_stage_code')]

    def __str__(self):
        return f'{self.route} · {self.position}. {self.name}'


class ApprovalRouteGraphRevision(BaseTimestampedModel):
    """Versioned graph of a route template. Only a published revision is executable."""
    STATUS_CHOICES = [('DRAFT', 'Черновик'), ('PUBLISHED', 'Опубликован'), ('ARCHIVED', 'Архивный')]
    route = models.ForeignKey(ApprovalRouteTemplate, on_delete=models.CASCADE, related_name='graph_revisions')
    number = models.PositiveIntegerField('Версия', default=1)
    status = models.CharField('Статус', max_length=12, choices=STATUS_CHOICES, default='DRAFT', db_index=True)
    based_on = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='drafts')
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['route_id', '-number']
        constraints = [
            models.UniqueConstraint(fields=['route', 'number'], name='unique_approval_graph_revision_number'),
            models.UniqueConstraint(fields=['route'], condition=models.Q(status='DRAFT'),
                name='unique_draft_approval_graph_revision'),
            models.UniqueConstraint(fields=['route'], condition=models.Q(status='PUBLISHED'),
                name='unique_published_approval_graph_revision'),
        ]

    def __str__(self):
        return f'{self.route} · v{self.number} · {self.get_status_display()}'


class ApprovalGraphNode(BaseTimestampedModel):
    TYPE_CHOICES = [
        ('ENTRY', 'Точка входа'), ('STAGE', 'Этап согласования'), ('CONDITION', 'Условие'),
        ('AND', 'И'), ('OR', 'ИЛИ'), ('XOR', 'Только одна ветка'),
        ('JOIN', 'Объединение параллельных веток'), ('END', 'Точка завершения'),
    ]
    revision = models.ForeignKey(ApprovalRouteGraphRevision, on_delete=models.CASCADE, related_name='nodes')
    key = models.CharField('Ключ', max_length=64)
    node_type = models.CharField('Тип узла', max_length=12, choices=TYPE_CHOICES)
    name = models.CharField('Название', max_length=200)
    stage = models.ForeignKey(ApprovalStageTemplate, null=True, blank=True, on_delete=models.PROTECT,
        related_name='graph_nodes')
    x = models.IntegerField(default=40)
    y = models.IntegerField(default=40)
    config = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['y', 'x', 'pk']
        constraints = [models.UniqueConstraint(fields=['revision', 'key'], name='unique_approval_graph_node_key')]

    def __str__(self):
        return f'{self.get_node_type_display()}: {self.name}'


class ApprovalGraphEdge(BaseTimestampedModel):
    revision = models.ForeignKey(ApprovalRouteGraphRevision, on_delete=models.CASCADE, related_name='edges')
    source = models.ForeignKey(ApprovalGraphNode, on_delete=models.CASCADE, related_name='outgoing_edges')
    target = models.ForeignKey(ApprovalGraphNode, on_delete=models.CASCADE, related_name='incoming_edges')
    position = models.PositiveIntegerField(default=10)
    condition = models.JSONField(default=dict, blank=True)
    condition_label = models.CharField('Условие', max_length=200, blank=True)
    is_else = models.BooleanField('Ветка «Иначе»', default=False)

    class Meta:
        ordering = ['source_id', 'position', 'pk']
        constraints = [models.UniqueConstraint(fields=['revision', 'source', 'target'],
            name='unique_approval_graph_edge')]

    def __str__(self):
        return f'{self.source} → {self.target}'


class ApprovalRouteInstance(BaseTimestampedModel):
    STATUS_CHOICES = [('ACTIVE', 'На согласовании'), ('APPROVED', 'Согласовано'),
        ('RETURNED', 'Возвращено на доработку'), ('CANCELLED', 'Отменено')]
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='approval_route_instances')
    process = models.CharField('Процесс', max_length=20, choices=ApprovalAssignment.PROCESS_CHOICES)
    template = models.ForeignKey(ApprovalRouteTemplate, null=True, on_delete=models.SET_NULL, related_name='instances')
    document_type = models.CharField('Тип документа', max_length=80)
    document_id = models.CharField('Идентификатор документа', max_length=80)
    document_label = models.CharField('Документ', max_length=300)
    document_url = models.CharField('Ссылка', max_length=500, blank=True)
    round = models.PositiveIntegerField('Раунд', default=1)
    status = models.CharField('Статус', max_length=12, choices=STATUS_CHOICES, default='ACTIVE', db_index=True)
    initiated_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='initiated_approval_routes')
    snapshot = models.JSONField('Снимок маршрута', default=dict, editable=False)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [models.UniqueConstraint(fields=['company', 'process', 'document_type', 'document_id', 'round'],
            name='unique_document_approval_round')]


class ApprovalRouteInstanceStage(BaseTimestampedModel):
    STATUS_CHOICES = [('WAITING', 'Ожидает предыдущего этапа'), ('PENDING', 'Ожидает решения'),
        ('APPROVED', 'Согласовано'), ('RETURNED', 'Возвращено'), ('CANCELLED', 'Отменено'), ('SKIPPED', 'Не требуется')]
    instance = models.ForeignKey(ApprovalRouteInstance, on_delete=models.CASCADE, related_name='stages')
    template_stage = models.ForeignKey(ApprovalStageTemplate, null=True, on_delete=models.SET_NULL, related_name='instance_stages')
    code = models.CharField(max_length=50)
    name = models.CharField(max_length=200)
    position = models.PositiveIntegerField(default=100)
    launch_mode = models.CharField(max_length=12, choices=ApprovalStageTemplate.LAUNCH_CHOICES, default='SEQUENTIAL')
    parallel_group = models.CharField(max_length=50, blank=True)
    lead_user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                                  related_name='+', verbose_name='Обязательный согласующий')
    decision_rule = models.CharField(max_length=8, choices=ApprovalStageTemplate.DECISION_CHOICES, default='ANY')
    is_required = models.BooleanField(default=True)
    node_key = models.CharField(max_length=64, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='WAITING', db_index=True)

    class Meta:
        ordering = ['position', 'pk']
        constraints = [models.UniqueConstraint(fields=['instance', 'code'], name='unique_approval_instance_stage')]


class ApprovalRouteAssignee(BaseTimestampedModel):
    STATUS_CHOICES = [('PENDING', 'Ожидает'), ('APPROVED', 'Согласовано'), ('RETURNED', 'Возвращено'), ('CANCELLED', 'Отменено')]
    stage = models.ForeignKey(ApprovalRouteInstanceStage, on_delete=models.CASCADE, related_name='assignees')
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name='approval_route_assignments')
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='PENDING')
    is_active = models.BooleanField(default=True)
    task_id = models.PositiveBigIntegerField(null=True, blank=True, db_index=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    comment = models.TextField(blank=True, max_length=4000)

    class Meta:
        ordering = ['pk']
        constraints = [models.UniqueConstraint(fields=['stage', 'user'], condition=models.Q(is_active=True),
            name='unique_active_approval_stage_assignee')]


class ApprovalRouteEvent(models.Model):
    EVENT_CHOICES = [('START', 'Запущено'), ('DECISION', 'Решение'), ('RETURN', 'Возврат'),
        ('REASSIGN', 'Переназначение'), ('CANCEL', 'Отмена'), ('COMPLETE', 'Завершено')]
    instance = models.ForeignKey(ApprovalRouteInstance, on_delete=models.CASCADE, related_name='events')
    stage = models.ForeignKey(ApprovalRouteInstanceStage, null=True, blank=True, on_delete=models.CASCADE, related_name='events')
    event = models.CharField(max_length=12, choices=EVENT_CHOICES)
    actor = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
    previous_user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    new_user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    comment = models.TextField(blank=True, max_length=4000)
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'pk']

from django.core.exceptions import ValidationError
from django.db.models.signals import m2m_changed, pre_save
from django.dispatch import receiver
from core.fixture_loading import is_loading_fixture


@receiver(m2m_changed, sender=User.production_additional_objects.through)
@receiver(m2m_changed, sender=User.assigned_objects.through)
def validate_object_assignments(sender, instance, action, reverse, pk_set, **kwargs):
    if is_loading_fixture():return
    if action != 'pre_add':
        return
    if reverse:
        invalid = User.objects.filter(pk__in=pk_set).exclude(company_id=instance.company_id).exists()
    else:
        from apps.projects.models import ConstructionObject
        invalid = ConstructionObject.objects.filter(pk__in=pk_set).exclude(company_id=instance.company_id).exists()
    if invalid:
        raise ValidationError('Нельзя назначить объект другой компании.')


@receiver(pre_save, sender=User)
def protect_assignment_company(sender, instance, raw=False, **kwargs):
    if raw:return
    if instance.timesheet_employee_id:
        from apps.resources.models import Employee
        if not instance.company_id or not Employee.objects.filter(
                pk=instance.timesheet_employee_id, company_id=instance.company_id).exists():
            raise ValidationError('Сотрудник по табелю должен относиться к компании пользователя.')
    if instance.pk and (instance.assigned_objects.exclude(company_id=instance.company_id).exists() or instance.production_additional_objects.exclude(company_id=instance.company_id).exists()):
        raise ValidationError('Перед сменой компании удалите назначения строительных объектов.')


@receiver(m2m_changed,sender=User.assigned_objects.through)
def reset_daily_task_subscriptions(sender,instance,action,reverse,**kwargs):
    if is_loading_fixture():return
    if action not in {'post_remove','post_clear'} or reverse:return
    from apps.planning.models import DailyTaskCursor,WorkTask
    from apps.planning.task_services import state
    ids=instance.assigned_objects.values_list('pk',flat=True)
    DailyTaskCursor.objects.filter(user=instance).exclude(construction_object_id__in=ids).delete()
    for task in WorkTask.objects.filter(assigned_to=instance,kind='FACT',status='OPEN').exclude(construction_object_id__in=ids):state(task,'SUPERSEDED',text='Объект больше не закреплен за исполнителем.')


class OneCConnection(models.Model):
    metadata_labels = models.JSONField(default=dict, blank=True)
    metadata_server = models.CharField(max_length=255, blank=True)
    metadata_database = models.CharField(max_length=128, blank=True)
    company = models.OneToOneField(Company, on_delete=models.CASCADE)
    server = models.CharField(max_length=255, default='msk-db')
    database = models.CharField(max_length=128, default='zup')
    trust_certificate = models.BooleanField(default=False)
    diagnostic_interval_minutes = models.PositiveIntegerField(default=0)
    positions_interval_minutes = models.PositiveIntegerField(default=0)
    employees_interval_minutes = models.PositiveIntegerField(default=0)
    timesheets_interval_minutes = models.PositiveIntegerField(default=0)
    positions_schedule = models.JSONField(default=dict, blank=True)
    employees_schedule = models.JSONField(default=dict, blank=True)
    timesheets_schedule = models.JSONField(default=dict, blank=True)
    uat_sync_enabled = models.BooleanField(default=True)
    uat_sync_time = models.TimeField(default=time(1, 0))
    uat_sync_lookback_days = models.PositiveSmallIntegerField(default=7)
    active_until = models.DateTimeField(null=True, blank=True)


class OneCDiagnosticRun(models.Model):
    import uuid
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    connection = models.ForeignKey(OneCConnection, on_delete=models.CASCADE, related_name='runs')
    created_by = models.ForeignKey('User', null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True)
    status = models.CharField(max_length=12, default='QUEUED', choices=[('QUEUED','Ожидает'),('RUNNING','Выполняется'),('DONE','Завершено'),('ERROR','Ошибка')])
    server = models.CharField(max_length=255)
    database = models.CharField(max_length=128)
    trust_certificate = models.BooleanField(default=False)
    report = models.JSONField(default=dict)
    error = models.TextField(blank=True)


class ZupTimesheetEntry(models.Model):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='zup_timesheet_entries')
    employee = models.ForeignKey(
        'resources.Employee', on_delete=models.PROTECT, related_name='zup_timesheet_entries',
        verbose_name='Сотрудник',
    )
    date = models.DateField('Дата табеля')
    source_key = models.CharField('Ключ вида времени', max_length=100)
    time_code = models.CharField('Код времени', max_length=30, blank=True)
    time_name = models.CharField('Вид использования времени', max_length=250, blank=True)
    hours = models.DecimalField('Часы', max_digits=10, decimal_places=3, default=0)
    days = models.DecimalField('Дни', max_digits=10, decimal_places=3, default=0)
    is_present = models.BooleanField('Фактически работал', default=False)
    source_table = models.CharField(max_length=180, blank=True, editable=False)
    import_run = models.ForeignKey(
        OneCDiagnosticRun, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='timesheet_entries', editable=False,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date', 'employee_id', 'source_key']
        constraints = [models.UniqueConstraint(
            fields=['company', 'employee', 'date', 'source_key'],
            name='unique_zup_timesheet_employee_day_kind',
        )]
        indexes = [
            models.Index(fields=['company', 'date', 'is_present'], name='zup_timesheet_presence'),
            models.Index(fields=['employee', 'date'], name='zup_timesheet_employee_day'),
        ]

    def __str__(self):
        return f'{self.employee} · {self.date} · {self.time_code or self.time_name or self.source_key}'

from .invitation_models import CompanyMailSettings,InvitationBatch,SentEmail,UserInvitation
from .training_models import TrainingCopy, TrainingResetRun, TrainingTicketUse
from .uat_sync_models import UatDepartment,UatVehicle,UatWaybill,UatWaybillTask,UatRepairSheet


class PassTaskMatrix(BaseTimestampedModel):
    company = models.OneToOneField(Company, on_delete=models.CASCADE, related_name='pass_task_matrix')
    restricted = models.BooleanField(default=False)
    executors = models.ManyToManyField(User, blank=True, related_name='+')
    changed_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name='+')
