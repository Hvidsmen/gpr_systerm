import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('personnel', '0076_movement_travel_cancellation_personal_data')]

    operations = [
        migrations.AddField(
            model_name='recruitmentrequest',
            name='camp',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name='recruitment_requests', to='personnel.camp', verbose_name='Местонахождение'),
        ),
    ]
