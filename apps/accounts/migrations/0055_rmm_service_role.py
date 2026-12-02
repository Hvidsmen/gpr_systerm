from django.db import migrations


def seed_role(apps, schema_editor):
    Role = apps.get_model('accounts', 'Role')
    Role.objects.using(schema_editor.connection.alias).update_or_create(
        code='RMM_SERVICE',
        defaults={
            'name': 'Служба РММ',
            'description': 'Роль создана; права доступа будут назначены отдельно.',
        },
    )


class Migration(migrations.Migration):

    dependencies = [('accounts', '0054_approvalnotice_delivery_backend')]

    operations = [migrations.RunPython(seed_role, migrations.RunPython.noop)]
