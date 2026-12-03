from django.db import migrations


def ensure_role(apps, schema_editor):
    Role = apps.get_model('accounts', 'Role')
    Role.objects.using(schema_editor.connection.alias).update_or_create(
        code='RMM_SERVICE',
        defaults={
            'name': 'Служба РММ',
            'description': 'Добавляет людей в ГПР и СМГ только по разрешённым группам должностей.',
        },
    )


class Migration(migrations.Migration):

    dependencies = [('accounts', '0057_user_access_groups')]

    operations = [migrations.RunPython(ensure_role, migrations.RunPython.noop)]
