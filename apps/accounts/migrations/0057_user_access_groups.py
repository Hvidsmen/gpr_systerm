from django.db import migrations, models


def copy_primary_groups(apps, schema_editor):
    User = apps.get_model('accounts', 'User')
    through = User.access_groups.through
    rows = [
        through(user_id=user_id, accessgroup_id=group_id)
        for user_id, group_id in User.objects.exclude(access_group_id=None).values_list('pk', 'access_group_id')
    ]
    # Each user has only one legacy primary group and the M2M table is new,
    # so these pairs are unique by construction.  Do not use
    # ``ignore_conflicts`` here: the production MS SQL backend does not
    # support it and would reject the migration before the candidate starts.
    through.objects.bulk_create(rows)


class Migration(migrations.Migration):
    dependencies = [('accounts', '0056_unify_gpr_smg_approval_assignments')]

    operations = [
        migrations.AddField(
            model_name='user',
            name='access_groups',
            field=models.ManyToManyField(
                blank=True,
                related_name='access_members',
                to='accounts.accessgroup',
                verbose_name='Группы доступа',
            ),
        ),
        migrations.RunPython(copy_primary_groups, migrations.RunPython.noop),
    ]
