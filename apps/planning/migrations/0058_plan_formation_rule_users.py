from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('accounts', '0055_rmm_service_role'),
        ('planning', '0057_rmm_formation_role'),
    ]

    operations = [
        migrations.AddField(
            model_name='planformationrule',
            name='users',
            field=models.ManyToManyField(
                blank=True,
                related_name='plan_formation_rules',
                to='accounts.user',
                verbose_name='Конкретные сотрудники',
            ),
        ),
    ]
