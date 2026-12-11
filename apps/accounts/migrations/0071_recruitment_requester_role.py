from django.db import migrations


def seed_role(apps, schema_editor):
    Role = apps.get_model('accounts', 'Role')
    Role.objects.using(schema_editor.connection.alias).update_or_create(
        code='RECRUITMENT_REQUESTER',
        defaults={
            'name': 'Заявки на подбор персонала',
            'description': (
                'Создание, просмотр и корректировка заявок на подбор персонала '
                'без доступа к банку кандидатов и кадровым разделам.'
            ),
        },
    )


class Migration(migrations.Migration):
    dependencies = [('accounts', '0070_zup_timesheets')]
    operations = [migrations.RunPython(seed_role, migrations.RunPython.noop)]
