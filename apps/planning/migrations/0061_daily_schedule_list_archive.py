from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('planning', '0060_unify_gpr_smg_formation_rules')]
    operations = [
        migrations.AddField(
            model_name='dailyschedule', name='archive_original_status',
            field=models.CharField(blank=True, max_length=12, verbose_name='Статус до архивирования'),
        ),
        migrations.AddField(
            model_name='dailyschedule', name='archived_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Дата архивирования'),
        ),
        migrations.AddField(
            model_name='dailyschedule', name='archived_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name='archived_daily_schedules', to=settings.AUTH_USER_MODEL, verbose_name='Архивировал'),
        ),
        migrations.AddField(
            model_name='dailyschedule', name='is_archived',
            field=models.BooleanField(db_index=True, default=False, verbose_name='В архиве списка'),
        ),
    ]
