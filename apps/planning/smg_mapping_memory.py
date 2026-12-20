"""Confirmed catalogue choices for one user's Excel imports at one site."""
import json
from collections import defaultdict

from core.excel_mapping import name_key
from .models import SmgImportChoices


def source_key(row, work_unit):
    # Plan and fact occupy different Excel rows. Dates, row numbers and
    # workbook/sheet titles can all change between imports.
    parts = (
        row['kind'], name_key(row['section']), name_key(row.get('facility')),
        name_key(row['name']), work_unit or name_key(row['unit']),
    )
    return json.dumps(parts, ensure_ascii=False)


def scope(user, obj):
    return dict(company_id=user.company_id, user_id=user.pk, project_id=obj.project_id,
                construction_object_id=obj.pk)


def load_choices(user, obj):
    return SmgImportChoices.objects.filter(**scope(user, obj)).values_list('choices', flat=True).first() or {}


def remember_choices(user, obj, lines, rows):
    """Run inside the import transaction, after all dates have succeeded."""
    accepted = {(row['target_type'], row['target_id'], row['month']) for row in rows if not row.get('kept')}
    targets = defaultdict(set)
    # Several Excel names can feed the same sum. Keep each original match.
    for line in lines:
        if line['skip']:
            continue
        target = line['matched_target']
        if any((*target, cell['month']) in accepted for cell in line['values']):
            targets[line['source_key']].add(target)
    if not targets:
        return
    # Conflicting assignments for identical source labels require a fresh
    # decision next time. Never use row order to guess which target was meant.
    changes = {key: list(next(iter(values))) if len(values) == 1 else None
               for key, values in targets.items()}
    memory, created = SmgImportChoices.objects.select_for_update().get_or_create(
        **scope(user, obj), defaults={'choices': changes},
    )
    if created or all(key in memory.choices and memory.choices[key] == value for key, value in changes.items()):
        return
    memory.choices.update(changes)
    memory.save(update_fields=['choices', 'updated_at'])
