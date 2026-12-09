from django.db import migrations


def sync_employed_positions(apps, schema_editor):
    Candidate = apps.get_model('personnel', 'TalentPoolCandidate')
    rows = Candidate.objects.filter(stage='EMPLOYED', employed_employee__isnull=False).select_related(
        'employed_employee__position')
    updates = []
    for candidate in rows.iterator():
        employee = candidate.employed_employee
        if not employee.position_id:
            continue
        source = dict(candidate.source_data or {})
        label = employee.zup_position_name or employee.position.name
        changed = candidate.position_id != employee.position_id
        if label and source.get('position') != label:
            source['position'] = label
            changed = True
        if not changed:
            continue
        candidate.position_id = employee.position_id
        candidate.source_data = source
        updates.append(candidate)
    if updates:
        Candidate.objects.bulk_update(updates, ['position', 'source_data'])


class Migration(migrations.Migration):
    dependencies = [('personnel', '0078_recruitmentrequest_approval_round_and_more')]
    operations = [migrations.RunPython(sync_employed_positions, migrations.RunPython.noop)]
