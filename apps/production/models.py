"""
Модели модуля производства (Production).
Хранят факты выполнения работ: объёмы, должности, техника, топливо.
"""

from core.fact_history import ActualHistoryMixin

from django.db import models, transaction
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from core.models import BaseCompanyModel


class DeviationReason(BaseCompanyModel):
    """Справочник причин отклонений факта от плана."""

    code = models.CharField(_("код"), max_length=20, blank=True, editable=False, unique=True)
    name = models.CharField(_("название"), max_length=150)
    description = models.TextField(_("описание"), blank=True)
    is_active = models.BooleanField(_("активна"), default=True)

    class Meta:
        verbose_name = _("причина отклонения")
        verbose_name_plural = _("причины отклонений")
        ordering = ["code"]

    def __str__(self):
        return self.name


class DailyFact(ActualHistoryMixin, BaseCompanyModel):
    outside_smg = models.BooleanField("Вне СМГ", default=False)
    # Keep the six decimal places of the SMG, including imported daily volumes.
    # The separately entered actual_quantity retains its three-place limit.
    smg_plan_quantity = models.DecimalField("План СМГ на дату ввода", max_digits=18, decimal_places=6, null=True, blank=True)
    operational_key = models.UUIDField("Идентификатор оперативной работы", null=True, blank=True, default=None)
    operational_name = models.CharField("Название прочей работы", max_length=255, blank=True, default="")
    operational_unit = models.CharField("Единица измерения прочей работы", max_length=50, blank=True, default="")

    """Дневной факт выполнения работы (объём)."""

    project_work = models.ForeignKey(
        "works.ProjectWork",
        on_delete=models.CASCADE,
        related_name="daily_facts",
        verbose_name=_("работа"),
    )
    work_item = models.ForeignKey(
        "works.ProjectWorkItem",
        on_delete=models.CASCADE,
        related_name="daily_facts",
        verbose_name=_("работа в составе комплекса"),
        blank=True,
        null=True,
    )
    date = models.DateField(_("дата"))
    actual_quantity = models.DecimalField(
        _("фактический объём"), max_digits=12, decimal_places=3, default=0
    )
    actual_value = models.DecimalField(
        _("фактическая стоимость"), max_digits=15, decimal_places=2, default=0
    )
    reported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reported_facts",
        verbose_name=_("внёс"),
    )
    deviation_reason = models.ForeignKey(
        DeviationReason,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="facts",
        verbose_name=_("причина отклонения"),
    )
    comment = models.TextField(_("комментарий"), blank=True)
    actuation_type = models.CharField('Актировка работы', max_length=16, blank=True, default='',
        choices=[('DAY', 'Дневная'), ('NIGHT', 'Ночная'), ('FULL_DAY', 'Суточная')])
    actuation_reason = models.TextField('Причина актировки работы', blank=True, default='')
    actuation_reason_ids = models.JSONField('Выбранные причины актировки', default=list, blank=True)

    class Meta:
        verbose_name = _("дневной факт")
        verbose_name_plural = _("дневные факты")
        ordering = ["-date", "project_work"]
        indexes = [models.Index(fields=['company','date','project_work'],name='prod_fact_company_day_work')]
        constraints = [
            models.UniqueConstraint(
                fields=["project_work", "work_item", "date"],
                condition=models.Q(work_item__isnull=False),
                name="unique_item_fact",
            ),
            models.UniqueConstraint(
                fields=["project_work", "date"],
                condition=models.Q(work_item__isnull=True, operational_key__isnull=True),
                name="unique_simple_fact",
            ),
            models.UniqueConstraint(fields=["date", "operational_key"], condition=models.Q(operational_key__isnull=False), name="unique_operational_fact"),
        ]

    def clean(self):
        super().clean()
        if self.project_work_id:
            work = self.project_work
            if hasattr(work,'merged_source'):
                raise ValidationError({'project_work':'Исходная работа архивная. Вводите факт в работу в составе комплекса комплекса работ.'})
            if self.company_id != work.company_id:
                raise ValidationError({"project_work": "Работа другой компании."})
            if work.kind == "SIMPLE" and self.work_item_id:
                raise ValidationError(
                    {"work_item": "Самостоятельная работа не имеет работ в составе комплекса."}
                )
            if self.operational_key:
                if work.kind != "COMPOSITE" or self.work_item_id:
                    raise ValidationError({"operational_name": "Оперативная работа должна находиться внутри комплекса."})
                if not self.operational_name.strip() or not self.operational_unit.strip():
                    raise ValidationError({"operational_name": "Укажите название и единицу измерения прочей работы."})
            elif self.operational_name or self.operational_unit:
                raise ValidationError({"operational_name": "Некорректная оперативная работа."})
            if work.kind == "COMPOSITE" and not self.work_item_id and not self.operational_key:
                raise ValidationError(
                    {"work_item": "Выберите работу в составе комплекса комплекса работ."}
                )
            if self.work_item_id and (
                self.work_item.project_work_id != work.pk
                or self.work_item.company_id != self.company_id
            ):
                raise ValidationError(
                    {"work_item": "Работа в составе комплекса другой работы или компании."}
                )
        if (
            self.deviation_reason_id
            and self.deviation_reason.company_id != self.company_id
        ):
            raise ValidationError({"deviation_reason": "Причина другой компании."})
        if not isinstance(self.actuation_reason_ids,list) or any(type(pk) is not int or pk<=0 for pk in self.actuation_reason_ids):
            raise ValidationError({'actuation_reason': 'Некорректный список причин актировки.'})
        if self.actuation_reason_ids:
            from .actuation_models import ActuationReason
            reasons=list(ActuationReason.objects.filter(company_id=self.company_id,pk__in=self.actuation_reason_ids))
            retained=type(self).objects.filter(pk=self.pk).values_list('actuation_reason_ids',flat=True).first() or []
            if len(reasons)!=len(set(self.actuation_reason_ids)) or any(r.status not in {'APPROVED','PENDING'} and r.pk not in retained for r in reasons):
                raise ValidationError({'actuation_reason': 'Выбрана чужая или удалённая причина актировки.'})
            if not self.actuation_type:
                raise ValidationError({'actuation_type': 'Выберите вид актировки для указанных причин.'})
        if self.actuation_type:
            if not self.actuation_reason.strip():
                raise ValidationError({'actuation_reason': 'Укажите причину актировки этой работы.'})
        elif self.actuation_reason:
            raise ValidationError({'actuation_type': 'Выберите вид актировки или очистите причину.'})
        if self.actual_quantity and self.project_work_id and self.date and WorkOpeningBalance.objects.filter(
            company_id=self.company_id, project_work_id=self.project_work_id, work_item_id=self.work_item_id,
            date__gt=self.date, quantity__gt=0).exists():
            raise ValidationError({'date': 'Дата раньше начала учёта входящего остатка. Исправьте остаток у администратора, чтобы не задвоить объём.'})
        if self.actual_quantity is not None and self.actual_quantity < 0:
            raise ValidationError(
                {"actual_quantity": "Объём не может быть отрицательным."}
            )

    @transaction.atomic
    def save(self, *args, **kwargs):
        from decimal import Decimal, InvalidOperation

        from apps.works.models import ProjectWork
        try:clearing = self.actual_quantity is not None and Decimal(str(self.actual_quantity)) == 0
        except (InvalidOperation, TypeError, ValueError):clearing = False
        if clearing and self.project_work_id:
            # Match collaboration's object-before-work lock order for every zero writer.
            from apps.projects.models import ConstructionObject
            object_id=ProjectWork.objects.filter(pk=self.project_work_id,company_id=self.company_id).values_list('section__construction_object_id',flat=True).first()
            ConstructionObject.objects.filter(pk=object_id,company_id=self.company_id).update(name=models.F('name'))
        if self.project_work_id:
            self.project_work=ProjectWork.objects.select_for_update().get(pk=self.project_work_id)
        # Composite value is a cost allocation; completion is calculated separately.
        factor = Decimal("1")
        self.full_clean(exclude=["actual_value"])
        if self.work_item_id and self.work_item.quantity_per_unit <= 0:
            raise ValidationError("Норматив должен быть больше нуля.")
        if self.work_item_id:
            factor = (
                self.work_item.weight
                / Decimal("100")
                / self.work_item.quantity_per_unit
            )
        self.actual_value = (
            Decimal(self.actual_quantity) * self.project_work.unit_price * factor
        ).quantize(Decimal("0.01"))
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"actual_value"}
        result=super().save(*args, **kwargs)
        if clearing and type(self).objects.filter(pk=self.pk,actual_quantity=0).exists():
            from .collaboration import detach_work
            detach_work(self)
        return result

    def __str__(self):
        return f"{self.project_work} — {self.date}: {self.actual_quantity}"


class OperationalWorkMatch(BaseCompanyModel):
    fact = models.OneToOneField(DailyFact, on_delete=models.CASCADE, related_name='operational_match', verbose_name='прочая работа')
    target_work = models.ForeignKey('works.ProjectWork', on_delete=models.PROTECT, related_name='operational_matches', verbose_name='работа справочника')
    target_item = models.ForeignKey('works.ProjectWorkItem', on_delete=models.PROTECT, null=True, blank=True, related_name='operational_matches', verbose_name='работа в составе комплекса')
    matched_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='operational_work_matches', verbose_name='сопоставил')

    class Meta:
        ordering = ['-created_at', '-pk']

    @property
    def target_label(self):
        return str(self.target_item or self.target_work)


class OperationalWorkMatchRule(BaseCompanyModel):
    construction_object = models.ForeignKey('projects.ConstructionObject', on_delete=models.CASCADE, related_name='operational_match_rules')
    normalized_name = models.CharField(max_length=255)
    target_work = models.ForeignKey('works.ProjectWork', on_delete=models.PROTECT, related_name='operational_match_rules')
    target_item = models.ForeignKey('works.ProjectWorkItem', on_delete=models.PROTECT, null=True, blank=True, related_name='operational_match_rules')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='operational_work_match_rules')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['company','construction_object','normalized_name'], name='unique_operational_match_rule_name')]


class ObjectResourceRecord(BaseCompanyModel):
    construction_object = models.ForeignKey(
        "projects.ConstructionObject",
        on_delete=models.PROTECT,
        verbose_name="Строительный объект",
        related_name="%(class)s_records",
    )

    class Meta:
        abstract = True

    def clean(self):
        super().clean()
        if (
            self.construction_object_id
            and self.company_id
            and self.construction_object.company_id != self.company_id
        ):
            raise ValidationError({"construction_object": "Объект другой компании."})
        for field in ("brigade", "equipment_type"):
            value = getattr(self, field, None)
            if value and self.company_id and value.company_id != self.company_id:
                raise ValidationError({field: "Ресурс другой компании."})
        for field in self._meta.fields:
            value = getattr(self, field.attname)
            if (
                isinstance(field, (models.DecimalField, models.IntegerField))
                and field.name not in ("id",)
                and value is not None
                and value < 0
            ):
                raise ValidationError(
                    {field.name: "Значение не может быть отрицательным."}
                )


class LaborFact(ActualHistoryMixin, ObjectResourceRecord):
    """Факт по людским ресурсам (бригадам)."""

    date = models.DateField(_("дата"))
    brigade = models.ForeignKey(
        "resources.Brigade",
        on_delete=models.PROTECT,
        related_name="labor_facts",
        verbose_name=_("бригада"),
    )
    planned_workers = models.IntegerField(
        _("план, чел"), default=0, null=True, blank=True
    )
    actual_workers = models.IntegerField(
        _("факт, чел"), default=0, null=True, blank=True
    )
    planned_hours = models.DecimalField(
        _("план, чел-час"), max_digits=8, decimal_places=2, null=True, blank=True
    )
    actual_hours = models.DecimalField(
        _("факт, чел-час"), max_digits=8, decimal_places=2, null=True, blank=True
    )
    hourly_rate = models.DecimalField(
        _("ставка, ₽/час"), max_digits=10, decimal_places=2, null=True, blank=True
    )
    comment = models.TextField(_("комментарий"), blank=True)

    class Meta:
        unique_together = [["construction_object", "date", "brigade"]]
        verbose_name = _("факт по людям")
        verbose_name_plural = _("факты по людям")
        ordering = ["-date", "brigade"]

    def __str__(self):
        work_name = self.construction_object.name
        return f"{self.brigade} — {self.date}: {self.actual_workers} чел. ({work_name})"


class LaborPlan(ObjectResourceRecord):
    """План по людским ресурсам на день."""

    date = models.DateField(_("дата"))
    brigade = models.ForeignKey(
        "resources.Brigade",
        on_delete=models.PROTECT,
        related_name="labor_plans",
        verbose_name=_("бригада"),
    )
    planned_workers = models.IntegerField(_("план, чел"), default=0)
    planned_hours = models.DecimalField(
        _("план, чел-час"), max_digits=8, decimal_places=2, null=True, blank=True
    )
    hourly_rate = models.DecimalField(
        _("ставка, ₽/час"), max_digits=10, decimal_places=2, null=True, blank=True
    )
    comment = models.TextField(_("комментарий"), blank=True)

    class Meta:
        verbose_name = _("план по людям")
        verbose_name_plural = _("планы по людям")
        ordering = ["date", "brigade"]
        unique_together = [["construction_object", "date", "brigade"]]

    def __str__(self):
        return f"{self.brigade} — {self.date}: {self.planned_workers} чел."


class EquipmentPlan(ObjectResourceRecord):
    """План по технике на день."""

    date = models.DateField(_("дата"))
    equipment_type = models.ForeignKey(  # ← ИЗМЕНИЛИ на ForeignKey
        "resources.EquipmentType",
        on_delete=models.PROTECT,
        related_name="equipment_plans",
        verbose_name=_("вид техники"),
    )
    equipment_number = models.CharField(
        _("гос. номер / инв. №"), max_length=50, blank=True
    )
    planned_count = models.IntegerField(_("план, ед"), default=0)
    planned_machine_hours = models.DecimalField(
        _("план, маш-час"), max_digits=8, decimal_places=2, null=True, blank=True
    )
    hourly_rate = models.DecimalField(
        _("ставка, ₽/маш-час"), max_digits=10, decimal_places=2, null=True, blank=True
    )
    comment = models.TextField(_("комментарий"), blank=True)

    class Meta:
        unique_together = [
            ["construction_object", "date", "equipment_type", "equipment_number"]
        ]
        verbose_name = _("план по технике")
        verbose_name_plural = _("планы по технике")
        ordering = ["date", "equipment_type__name"]

    def __str__(self):
        work_name = self.construction_object.name
        return f"{self.equipment_type.name} — {self.date}: {self.planned_count} ед. ({work_name})"


class EquipmentFact(ActualHistoryMixin, ObjectResourceRecord):
    """Факт по механизмам и технике."""

    project = models.ForeignKey('projects.Project',on_delete=models.PROTECT,null=True,blank=True,related_name='equipment_facts')
    construction_object = models.ForeignKey('projects.ConstructionObject',on_delete=models.PROTECT,null=True,blank=True,verbose_name='Строительный объект',related_name='equipmentfact_records')
    equipment = models.ForeignKey('resources.Equipment',on_delete=models.PROTECT,null=True,blank=True,related_name='summary_facts')
    date = models.DateField(_("дата"))
    equipment_type = models.ForeignKey(  # ← ИЗМЕНИЛИ на ForeignKey
        "resources.EquipmentType",
        on_delete=models.PROTECT,
        related_name="equipment_facts",
        verbose_name=_("вид техники"),
    )
    equipment_number = models.CharField(
        _("гос. номер / инв. №"),
        max_length=50,
        blank=True,
        help_text=_("Государственный регистрационный номер или инвентарный"),
    )
    planned_count = models.IntegerField(_("план, ед"), default=0)
    actual_count = models.IntegerField(_("факт, ед"), default=0)
    machine_hours = models.DecimalField(
        _("машино-часы"), max_digits=8, decimal_places=2, null=True, blank=True
    )
    hourly_rate = models.DecimalField(
        _("ставка, ₽/маш-час"), max_digits=10, decimal_places=2, null=True, blank=True
    )
    comment = models.TextField(_("комментарий"), blank=True)

    class Meta:
        constraints=[models.UniqueConstraint(fields=['project','construction_object','date','equipment_type','equipment_number'],name='unique_project_equipment_fact')]
        verbose_name = _("факт по технике")
        verbose_name_plural = _("факты по технике")
        ordering = ["-date", "equipment_type__name"]

    def __str__(self):
        work_name = self.construction_object.name if self.construction_object_id else self.project.name if self.project_id else 'Без проекта'
        return f"{self.equipment_type.name} — {self.date}: {self.machine_hours} м/ч ({work_name})"

    def clean(self):
        if self.construction_object_id:
            if not self.project_id:self.project=self.construction_object.project
            elif self.construction_object.project_id!=self.project_id:raise ValidationError({'construction_object':'Объект относится к другому проекту.'})
        if not self.project_id:raise ValidationError({'project':'Выберите проект.'})
        super().clean()

    def save(self,*args,**kwargs):
        if self.construction_object_id and not self.project_id:self.project_id=self.construction_object.project_id
        return super().save(*args,**kwargs)


class FuelFact(ActualHistoryMixin, ObjectResourceRecord):
    opening_balance = models.DecimalField("Остаток на начало, л", max_digits=15, decimal_places=2, default=0)
    received_liters = models.DecimalField("Поступление, л", max_digits=15, decimal_places=2, default=0)

    """Факт по ГСМ."""

    FUEL_TYPE_CHOICES = [
        ("DIESEL", _("Дизельное топливо")),
        ("PETROL_92", _("Бензин АИ-92")),
        ("PETROL_95", _("Бензин АИ-95")),
        ("PETROL_98", _("Бензин АИ-98")),
        ("GAS", _("Газ (пропан/метан)")),
        ("OIL", _("Масло моторное")),
        ("OTHER", _("Другое")),
    ]

    date = models.DateField(_("дата"))
    fuel_type = models.CharField(
        _("вид ГСМ"), max_length=20, choices=FUEL_TYPE_CHOICES, default="DIESEL"
    )
    actual_liters = models.DecimalField(
        _("Расход за день, л"), max_digits=10, decimal_places=2, default=0
    )
    actual_balance = models.DecimalField("Остаток, л", max_digits=15, decimal_places=2, default=0, blank=True)
    price_per_liter = models.DecimalField(
        _("цена за литр, ₽"), max_digits=8, decimal_places=2, null=True, blank=True
    )
    equipment_ref = models.CharField(
        _("привязка к технике"), max_length=150, blank=True, editable=False
    )
    comment = models.TextField(_("комментарий"), blank=True)

    class Meta:
        unique_together = [
            ["construction_object", "date", "fuel_type", "equipment_ref"]
        ]
        verbose_name = _("факт по ГСМ")
        verbose_name_plural = _("факты по ГСМ")
        ordering = ["-date", "fuel_type"]

    def __str__(self):
        work_name = self.construction_object.name
        return f"{self.get_fuel_type_display()} — {self.date}: {self.actual_liters} л ({work_name})"


class FuelPlan(ObjectResourceRecord):
    """План по ГСМ на день."""

    FUEL_TYPE_CHOICES = [
        ("DIESEL", _("Дизельное топливо")),
        ("PETROL_92", _("Бензин АИ-92")),
        ("PETROL_95", _("Бензин АИ-95")),
        ("PETROL_98", _("Бензин АИ-98")),
        ("GAS", _("Газ (пропан/метан)")),
        ("OIL", _("Масло моторное")),
        ("OTHER", _("Другое")),
    ]

    date = models.DateField(_("дата"))
    fuel_type = models.CharField(
        _("вид ГСМ"), max_length=20, choices=FUEL_TYPE_CHOICES, default="DIESEL"
    )
    planned_liters = models.DecimalField(
        _("Расход за день, л"), max_digits=10, decimal_places=2, default=0
    )
    planned_balance = models.DecimalField("Остаток, л", max_digits=15, decimal_places=2, default=0, blank=True)
    price_per_liter = models.DecimalField(
        _("цена за литр, ₽"), max_digits=8, decimal_places=2, null=True, blank=True
    )
    equipment_ref = models.CharField(
        _("привязка к технике"), max_length=150, blank=True, editable=False
    )
    comment = models.TextField(_("комментарий"), blank=True)

    class Meta:
        unique_together = [
            ["construction_object", "date", "fuel_type", "equipment_ref"]
        ]
        verbose_name = _("план по ГСМ")
        verbose_name_plural = _("планы по ГСМ")
        ordering = ["date", "fuel_type"]

    def __str__(self):
        work_name = self.construction_object.name
        return f"{self.get_fuel_type_display()} — {self.date}: {self.planned_liters} л ({work_name})"


class LegacyResourceRecord(BaseCompanyModel):
    source_model = models.CharField("Тип записи", max_length=50)
    source_pk = models.PositiveIntegerField("Исходный ID")
    payload = models.JSONField("Исходные данные", default=dict)
    reason = models.TextField("Причина ручного назначения")
    resolved = models.BooleanField("Назначен объект", default=False)
    construction_object = models.ForeignKey(
        "projects.ConstructionObject", on_delete=models.PROTECT, null=True, blank=True
    )
    restored_pk = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        unique_together = [["source_model", "source_pk"]]
        ordering = ["source_model", "source_pk"]


class DayActuation(ActualHistoryMixin, BaseCompanyModel):
    """Recorded shutdown of all work on a construction object for one day."""
    TYPES = [('DAY', 'Дневная'), ('NIGHT', 'Ночная'), ('FULL_DAY', 'Суточная')]
    construction_object = models.ForeignKey('projects.ConstructionObject', on_delete=models.CASCADE, verbose_name='Строительный объект')
    date = models.DateField('Дата')
    actuation_type = models.CharField('Тип актировки', max_length=16, choices=TYPES)
    reason = models.TextField('Причина актировки')
    reported_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['construction_object', 'date'], name='unique_object_day_actuation')]
        verbose_name = 'Актировка объекта за день'

    def clean(self):
        super().clean()
        if self.construction_object_id and self.construction_object.company_id != self.company_id:
            raise ValidationError({'construction_object': 'Объект другой компании.'})
        if not self.reason.strip():
            raise ValidationError({'reason': 'Укажите причину актировки.'})

from .dispatch_models import EmployeeActivity, EquipmentActivity, FactSectionDay
from .equipment_operations_models import EquipmentAssignment, EquipmentStateChange
from .transport_models import EquipmentCampStay, EquipmentTransportEvent, EquipmentDayRecord, EquipmentDayAllocation, EquipmentTransportControl

from .history_models import FactRevision
from .camp_fuel_models import CampFuelDay
from .transport_details_models import EquipmentDayDetails,EquipmentServiceStatus

from .dispatch_models import ProductionPresence

from .work_opening_models import WorkOpeningBalance  # noqa: F401,E402

from .actuation_models import ActuationReason, ActuationDocument
from .dispatch_models import ProductionLinkReceipt
