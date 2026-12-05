from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def backfill_planners(apps, schema_editor):
    User = apps.get_model('accounts', 'User')
    GlobalPlanVersion = apps.get_model('planning', 'GlobalPlanVersion')
    DailySchedule = apps.get_model('planning', 'DailySchedule')
    alias = schema_editor.connection.alias

    def candidate(owner):
        planners = User.objects.using(alias).filter(
            company_id=owner.company_id, is_active=True).filter(
                models.Q(role__code='PLANNER')
                | models.Q(access_group__role__code='PLANNER')
                | models.Q(access_groups__role__code='PLANNER')).distinct()
        if owner.created_by_id and planners.filter(
                pk=owner.created_by_id, assigned_objects__pk=owner.construction_object_id).exists():
            return owner.created_by_id
        assigned = planners.filter(assigned_objects__pk=owner.construction_object_id).order_by('pk').first()
        return assigned.pk if assigned else None

    for model in (GlobalPlanVersion, DailySchedule):
        for owner in model.objects.using(alias).filter(planner__isnull=True).iterator(chunk_size=500):
            planner_id = candidate(owner)
            if planner_id:
                model.objects.using(alias).filter(pk=owner.pk).update(planner_id=planner_id)


class Migration(migrations.Migration):
    dependencies = [('planning', '0068_auto_apply_approved_smg')]
    operations = [
        migrations.AddField(
            model_name='globalplanversion', name='planner',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name='responsible_global_versions', to=settings.AUTH_USER_MODEL,
                verbose_name='Ответственный планировщик'),
        ),
        migrations.AddField(
            model_name='dailyschedule', name='planner',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name='responsible_daily_schedules', to=settings.AUTH_USER_MODEL,
                verbose_name='Ответственный планировщик'),
        ),
        migrations.RunPython(backfill_planners, migrations.RunPython.noop),
    ]
