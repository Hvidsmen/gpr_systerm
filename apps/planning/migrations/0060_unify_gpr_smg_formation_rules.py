from django.db import migrations


def unify_rules(apps, schema_editor):
    Rule = apps.get_model('planning', 'PlanFormationRule')
    bundles = {}
    rules = Rule.objects.filter(process__in=['GPR', 'SMG']).prefetch_related('users')
    for rule in rules:
        user_ids = tuple(sorted(rule.users.values_list('pk', flat=True)))
        key = (
            rule.company_id, rule.role_code, rule.resource_kind,
            rule.construction_object_id, user_ids,
        )
        bundles.setdefault(key, []).append(rule)

    for key, rows in bundles.items():
        can_add = any(row.can_add for row in rows)
        can_edit = any(row.can_edit for row in rows)
        can_delete = any(row.can_delete for row in rows)
        user_ids = key[-1]
        scopes = {(row.group_id, row.ungrouped_only): row for row in rows}
        for (group_id, ungrouped_only), source in scopes.items():
            for process in ('GPR', 'SMG'):
                process_rows = [row for row in rows if row.process == process and
                    row.group_id == group_id and row.ungrouped_only == ungrouped_only]
                if not process_rows:
                    clone = Rule.objects.create(
                        company_id=source.company_id,
                        process=process,
                        role_code=source.role_code,
                        resource_kind=source.resource_kind,
                        group_id=group_id,
                        ungrouped_only=ungrouped_only,
                        construction_object_id=source.construction_object_id,
                        can_add=can_add,
                        can_edit=can_edit,
                        can_delete=can_delete,
                        changed_by_id=source.changed_by_id,
                    )
                    clone.users.set(user_ids)
                    continue
                for row in process_rows:
                    row.can_add = can_add
                    row.can_edit = can_edit
                    row.can_delete = can_delete
                    row.save(update_fields=['can_add', 'can_edit', 'can_delete', 'updated_at'])


class Migration(migrations.Migration):
    dependencies = [('planning', '0059_plan_formation_rule_ungrouped')]
    operations = [migrations.RunPython(unify_rules, migrations.RunPython.noop)]
