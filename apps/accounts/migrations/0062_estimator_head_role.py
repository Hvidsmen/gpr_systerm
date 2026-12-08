from django.db import migrations


def seed_role(apps, schema_editor):
    Role = apps.get_model('accounts', 'Role')
    Role.objects.using(schema_editor.connection.alias).update_or_create(
        code='ESTIMATOR_HEAD',
        defaults={
            'name': 'Руководитель сметчиков',
            'description': 'Видит все проверки цен, может выполнить проверку вместо сметчика или переназначить её другому сметчику.',
        },
    )


class Migration(migrations.Migration):

    dependencies = [('accounts', '0061_sentemail_delivery_trace')]

    operations = [migrations.RunPython(seed_role, migrations.RunPython.noop)]
