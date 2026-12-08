from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('personnel', '0074_recruitment_rejection_stages')]

    operations = [
        migrations.AddField(
            model_name='movementreviewrequest',
            name='cancelled_from_status',
            field=models.CharField(blank=True, editable=False, max_length=20, verbose_name='Статус до отмены'),
        ),
        migrations.AddField(
            model_name='movementreviewrequest',
            name='cancelled_from_travel_status',
            field=models.CharField(blank=True, editable=False, max_length=80, verbose_name='Статус поездки до отмены'),
        ),
    ]
