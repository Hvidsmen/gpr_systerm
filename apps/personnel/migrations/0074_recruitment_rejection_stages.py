from django.db import migrations, models


STAGES = [
    ('NEW', 'Новый'),
    ('SCREENING', 'На рассмотрении'),
    ('HR_INTERVIEW', 'Собеседование HR'),
    ('MANAGER_APPROVAL', 'Направлен на согласование Заказчику'),
    ('SECURITY_CHECK', 'На СБ'),
    ('SECURITY_REJECTED', 'Не согласован СБ'),
    ('MEDICAL_DOCUMENTS', 'На МК'),
    ('MEDICAL_REJECTED', 'Не прошёл МК (по состоянию здоровья)'),
    ('PASS_PROCESSING', 'На пропуске'),
    ('PASS_REJECTED', 'Отказ в пропуске'),
    ('SELECTED', 'Отобран'),
    ('READY', 'Готов к заезду'),
    ('TRANSFERRED', 'Поставлен на заезд'),
    ('ARRIVAL_APPROVED', 'Заезд согласован'),
    ('ARRIVED', 'Заехал'),
    ('EMPLOYED', 'Трудоустроен'),
    ('DISMISSED', 'Уволен'),
    ('RESERVE', 'Резерв'),
    ('REJECTED', 'Отказ работодателя'),
    ('WITHDRAWN', 'Отказ кандидата'),
    ('NOT_REQUIRED', 'Не потребовался'),
    ('NO_SHOW', 'Не заехал'),
    ('BLACKLIST', 'Черный список'),
]


class Migration(migrations.Migration):

    dependencies = [('personnel', '0073_restore_excel_base_cities')]

    operations = [
        migrations.AlterField(
            model_name='recruitmentcandidate',
            name='status',
            field=models.CharField(choices=STAGES, default='NEW', max_length=24, verbose_name='Статус'),
        ),
        migrations.AlterField(
            model_name='talentpoolcandidate',
            name='stage',
            field=models.CharField(choices=STAGES, default='NEW', max_length=24, verbose_name='Этап воронки'),
        ),
        migrations.AlterField(
            model_name='talentpoolstageevent',
            name='from_stage',
            field=models.CharField(choices=STAGES, max_length=24, verbose_name='Предыдущий этап'),
        ),
        migrations.AlterField(
            model_name='talentpoolstageevent',
            name='to_stage',
            field=models.CharField(choices=STAGES, max_length=24, verbose_name='Новый этап'),
        ),
    ]
