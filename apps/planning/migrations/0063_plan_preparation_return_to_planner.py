from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('planning', '0062_plan_preparation_service_stage'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='planpreparation', name='return_comment',
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name='planpreparation', name='returned_to_planner_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='planpreparation', name='returned_to_planner_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='returned_plan_preparations', to=settings.AUTH_USER_MODEL),
        ),
    ]
