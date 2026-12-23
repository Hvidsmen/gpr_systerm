"""Confirmed Excel choices at one site, with personal overrides."""
import json
import re
from collections import defaultdict

from core.excel_mapping import name_key
from .models import SmgImportChoices


def _normalize_key(key):
    # Also handle keys stored before "Инженер -Геодезист" and
    # "Инженер-геодезист" were treated as the same spelling.
    return re.sub(r' *[-‐‑] *', '-', key)


def source_key(row, work_unit):
    # Plan and fact occupy different Excel rows. Dates, row numbers and
    # workbook/sheet titles can all change between imports.
    parts = (
        row['kind'], name_key(row['section']), name_key(row.get('facility')),
        name_key(row['name']), work_unit or name_key(row['unit']),
    )
    return _normalize_key(json.dumps(parts, ensure_ascii=False))


def site_scope(user, obj):
    return dict(company_id=user.company_id, project_id=obj.project_id,
                construction_object_id=obj.pk)


def load_choices(user, obj):
    personal, shared = {}, {}
    records = SmgImportChoices.objects.filter(**site_scope(user, obj)).values_list('user_id', 'choices')
    for owner, choices in records.iterator():
        dest = personal if owner == user.pk else shared
        for key, target in choices.items():
            key = _normalize_key(key)
            if dest.setdefault(key, target) != target:
                dest[key] = None  # Disagreement, including a previous ambiguous import.
    # A personal conflict or stale target also takes precedence. The caller
    # will request a correction instead of selecting another user's target.
    return shared | personal, shared.keys() - personal.keys()


def remember_choices(user, obj, lines, rows):
    """Run inside the import transaction, after all dates have succeeded."""
    accepted = {(row['target_type'], row['target_id'], row['month']) for row in rows if not row.get('kept')}
    targets = defaultdict(set)
    # Several Excel names can feed the same sum. Keep each original match.
    for line in lines:
        if line['skip'] or not line.get('matched_target'):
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
        **site_scope(user, obj), user_id=user.pk, defaults={'choices': changes},
    )
    if created:
        return
    # Replace legacy spellings only for rows actually confirmed in this import.
    updated = {key: value for key, value in memory.choices.items() if _normalize_key(key) not in changes}
    updated.update(changes)
    if updated == memory.choices:
        return
    memory.choices = updated
    memory.save(update_fields=['choices', 'updated_at'])
