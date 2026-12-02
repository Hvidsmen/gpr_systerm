from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('planning', '0056_plan_formation_matrix')]

    operations = [
        migrations.AlterField(
            model_name='planformationrule',
            name='role_code',
            field=models.CharField(
                choices=[
                    ('MANAGER', 'Руководитель проекта'),
                    ('SITE_CHIEF', 'Начальник участка'),
                    ('TECH_HEAD', 'Техническая служба'),
                    ('SBO_HEAD', 'Служба СБО'),
                    ('RMM_SERVICE', 'Служба РММ'),
                ],
                max_length=20,
                verbose_name='Роль портала',
            ),
        ),
    ]
