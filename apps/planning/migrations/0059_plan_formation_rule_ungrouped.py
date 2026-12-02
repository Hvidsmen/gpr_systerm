from django.db import migrations, models


def add_ungrouped_scopes(apps, schema_editor):
    Rule = apps.get_model('planning', 'PlanFormationRule')
    seen = set()
    grouped = Rule.objects.filter(resource_kind='labor', group__isnull=False).prefetch_related('users')
    for rule in grouped:
        user_ids = tuple(sorted(rule.users.values_list('pk', flat=True)))
        key = (
            rule.company_id, rule.process, rule.role_code, rule.construction_object_id,
            rule.can_add, rule.can_edit, rule.can_delete, user_ids,
        )
        if key in seen:
            continue
        seen.add(key)
        ungrouped = Rule.objects.create(
            company_id=rule.company_id,
            process=rule.process,
            role_code=rule.role_code,
            resource_kind='labor',
            construction_object_id=rule.construction_object_id,
            ungrouped_only=True,
            can_add=rule.can_add,
            can_edit=rule.can_edit,
            can_delete=rule.can_delete,
            changed_by_id=rule.changed_by_id,
        )
        ungrouped.users.set(user_ids)


def remove_ungrouped_scopes(apps, schema_editor):
    Rule = apps.get_model('planning', 'PlanFormationRule')
    Rule.objects.filter(ungrouped_only=True).delete()


class Migration(migrations.Migration):
    dependencies = [('planning', '0058_plan_formation_rule_users')]
    operations = [
        migrations.AddField(
            model_name='planformationrule',
            name='ungrouped_only',
            field=models.BooleanField(default=False, verbose_name='Должности без группы'),
        ),
        migrations.RunPython(add_ungrouped_scopes, remove_ungrouped_scopes),
    ]
