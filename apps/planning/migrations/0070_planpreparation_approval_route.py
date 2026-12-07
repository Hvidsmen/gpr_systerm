from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('planning', '0069_plan_responsible_planner')]

    operations = [
        migrations.AddField(
            model_name='planpreparation',
            name='approval_route',
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text='Выбранные для этого плана согласующие по этапам.',
                verbose_name='Маршрут согласования плана',
            ),
        ),
    ]
