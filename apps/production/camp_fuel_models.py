"""Daily fuel stocks are shared by everyone working in a physical camp."""
from decimal import Decimal,ROUND_HALF_UP
from django.core.validators import MinValueValidator
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Round
from core.fact_history import ActualHistoryMixin
from core.models import BaseCompanyModel

# TOTAL remains only for the archived combined ledger. Current entry is split by fuel type.
ENTRY_FUEL_CHOICES=[('DIESEL','Дизельное топливо'),('PETROL_95','Бензин АИ-95')]
FUEL_CHOICES=[('TOTAL','ГСМ местонахождения'),('DIESEL','Дизельное топливо'),('PETROL_92','Бензин АИ-92'),('PETROL_95','Бензин АИ-95'),
    ('PETROL_98','Бензин АИ-98'),('GAS','Газ'),('OIL','Моторное масло'),('OTHER','Другое')]


def mass_tonnes(volume,density):
    return None if density is None else (Decimal(volume)*Decimal(density)).quantize(Decimal('.001'),rounding=ROUND_HALF_UP)


def volume_liters(volume):
    return (Decimal(volume)*Decimal(1000)).quantize(Decimal('1'),rounding=ROUND_HALF_UP)


def mass_kilograms(volume,density):
    return None if density is None else (Decimal(volume)*Decimal(density)*Decimal(1000)).quantize(Decimal('.001'),rounding=ROUND_HALF_UP)


class CampFuelDay(ActualHistoryMixin,BaseCompanyModel):
    camp=models.ForeignKey('personnel.Camp',on_delete=models.PROTECT,related_name='fuel_days',verbose_name='Местонахождение')
    date=models.DateField('Дата')
    fuel_type=models.CharField('ГСМ',max_length=20,choices=FUEL_CHOICES,default='TOTAL')
    opening_balance=models.DecimalField('Остаток на начало, м³',max_digits=15,decimal_places=3,default=0)
    received_liters=models.DecimalField('Приход, м³',max_digits=15,decimal_places=3,default=0)
    actual_liters=models.DecimalField('Расход, м³',max_digits=15,decimal_places=3,default=0)
    actual_balance=models.DecimalField('Остаток на конец, м³',max_digits=15,decimal_places=3,default=0,editable=False)
    opening_density=models.DecimalField('Плотность на начало дня, кг/л',max_digits=9,decimal_places=6,null=True,blank=True,validators=[MinValueValidator(Decimal('.000001'))])
    received_density=models.DecimalField('Плотность прихода, кг/л',max_digits=9,decimal_places=6,null=True,blank=True,validators=[MinValueValidator(Decimal('.000001'))])
    consumed_density=models.DecimalField('Плотность расхода, кг/л',max_digits=9,decimal_places=6,null=True,blank=True,validators=[MinValueValidator(Decimal('.000001'))])
    closing_density=models.DecimalField('Плотность на конец дня, кг/л',max_digits=9,decimal_places=6,null=True,blank=True,validators=[MinValueValidator(Decimal('.000001'))])
    comment=models.TextField('Комментарий',blank=True,max_length=4000)
    recorded_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,editable=False,related_name='+')

    class Meta:
        ordering=['date','fuel_type','pk']
        constraints=[models.UniqueConstraint(fields=['camp','fuel_type','date'],name='one_camp_fuel_type_day'),
            models.CheckConstraint(condition=models.Q(opening_balance__gte=0,received_liters__gte=0,actual_liters__gte=0,actual_balance__gte=0),name='camp_fuel_nonnegative'),
            models.CheckConstraint(condition=models.Q(actual_balance=Round(models.F('opening_balance')+models.F('received_liters')-models.F('actual_liters'),precision=3)),name='camp_fuel_balanced'),
            models.CheckConstraint(condition=(models.Q(opening_density__isnull=True)|models.Q(opening_density__gt=0)) & (models.Q(received_density__isnull=True)|models.Q(received_density__gt=0)) & (models.Q(consumed_density__isnull=True)|models.Q(consumed_density__gt=0)) & (models.Q(closing_density__isnull=True)|models.Q(closing_density__gt=0)),name='camp_fuel_positive_density')]

    @property
    def opening_liters(self):return volume_liters(self.opening_balance)

    @property
    def received_volume_liters(self):return volume_liters(self.received_liters)

    @property
    def consumed_volume_liters(self):return volume_liters(self.actual_liters)

    @property
    def closing_liters(self):return volume_liters(self.actual_balance)

    @property
    def opening_tonnes(self):return mass_tonnes(self.opening_balance,self.opening_density)

    @property
    def opening_kilograms(self):return mass_kilograms(self.opening_balance,self.opening_density)

    @property
    def received_kilograms(self):return mass_kilograms(self.received_liters,self.received_density)

    @property
    def consumed_kilograms(self):return mass_kilograms(self.actual_liters,self.consumed_density)

    @property
    def closing_tonnes(self):return mass_tonnes(self.actual_balance,self.closing_density)

    @property
    def closing_kilograms(self):return mass_kilograms(self.actual_balance,self.closing_density)

    @property
    def movement_liters(self):return self.received_volume_liters-self.consumed_volume_liters

    @property
    def movement_kilograms(self):
        if self.received_kilograms is None or self.consumed_kilograms is None:return None
        return self.received_kilograms-self.consumed_kilograms

    def clean(self):
        super().clean()
        if self.camp_id and self.camp.company_id!=self.company_id:raise ValidationError('Местонахождение другой компании.')

    def __str__(self):return f'{self.camp} · {self.get_fuel_type_display()} · {self.date}'
