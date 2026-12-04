from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('planning', '0061_daily_schedule_list_archive'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='planpreparation',
            name='services_dispatched_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='planpreparation',
            name='services_dispatched_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='dispatched_plan_resource_services', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name='planpreparation',
            name='services_fingerprint',
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name='planpreparation',
            name='services_round',
            field=models.PositiveIntegerField(default=0),
        ),
    ]
