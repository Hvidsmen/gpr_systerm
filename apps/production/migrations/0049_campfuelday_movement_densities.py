from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('production', '0048_allow_uat_day_without_recorder'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='campfuelday',
            name='camp_fuel_positive_density',
        ),
        migrations.AddField(
            model_name='campfuelday',
            name='received_density',
            field=models.DecimalField(
                blank=True,
                decimal_places=6,
                max_digits=9,
                null=True,
                validators=[MinValueValidator(Decimal('0.000001'))],
                verbose_name='Плотность прихода, кг/л',
            ),
        ),
        migrations.AddField(
            model_name='campfuelday',
            name='consumed_density',
            field=models.DecimalField(
                blank=True,
                decimal_places=6,
                max_digits=9,
                null=True,
                validators=[MinValueValidator(Decimal('0.000001'))],
                verbose_name='Плотность расхода, кг/л',
            ),
        ),
        migrations.AlterField(
            model_name='campfuelday',
            name='opening_density',
            field=models.DecimalField(
                blank=True,
                decimal_places=6,
                max_digits=9,
                null=True,
                validators=[MinValueValidator(Decimal('0.000001'))],
                verbose_name='Плотность на начало дня, кг/л',
            ),
        ),
        migrations.AlterField(
            model_name='campfuelday',
            name='closing_density',
            field=models.DecimalField(
                blank=True,
                decimal_places=6,
                max_digits=9,
                null=True,
                validators=[MinValueValidator(Decimal('0.000001'))],
                verbose_name='Плотность на конец дня, кг/л',
            ),
        ),
        migrations.AddConstraint(
            model_name='campfuelday',
            constraint=models.CheckConstraint(
                condition=(
                    (models.Q(opening_density__isnull=True) | models.Q(opening_density__gt=0))
                    & (models.Q(received_density__isnull=True) | models.Q(received_density__gt=0))
                    & (models.Q(consumed_density__isnull=True) | models.Q(consumed_density__gt=0))
                    & (models.Q(closing_density__isnull=True) | models.Q(closing_density__gt=0))
                ),
                name='camp_fuel_positive_density',
            ),
        ),
    ]
