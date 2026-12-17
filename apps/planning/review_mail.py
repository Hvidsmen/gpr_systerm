"""Changes between the two frozen GPR submissions associated with an approval task."""
from collections import defaultdict
from datetime import date
from decimal import Decimal
from itertools import groupby


def _metrics(snapshot):
    # Volumes accumulate over a month. Staffing, equipment and fuel balances
    # are levels: add parallel assignments on the same day only.
    values = defaultdict(lambda: defaultdict(Decimal))
    for work in snapshot.get('works', []):
        name = ' / '.join(filter(None, [work.get('complex_object_name'), work.get('name')]))
        items = {str(item['id']): item for item in work.get('items', [])}
        for row in work.get('plans', work.get('daily', [])):
            if row.get('origin') in ('FACT', 'OPENING'):
                continue
            item = items.get(str(row.get('item_id')))
            label = f"{name} / {item['name']}" if item else name
            unit = (item or work).get('unit', '')
            key = ('Работы', work['id'], row.get('item_id'), label, unit)
            values[key][row['date'][:7]] += Decimal(str(row['quantity']))

    resources = snapshot.get('resources', {})
    for kind, title, field, identity, ref, unit in (
        ('labor', 'Персонал', 'planned_workers', 'brigade_id', None, 'чел.'),
        ('equipment', 'Техника', 'planned_count', 'equipment_type_id', 'equipment_number', 'ед.'),
        ('fuel', 'ГСМ', 'planned_liters', 'fuel_type', 'equipment_ref', 'л'),
    ):
        for row in resources.get(kind, []):
            if row.get('origin') in ('FACT', 'OPENING'):
                continue
            day = row['date']
            number = row.get(ref) or ''
            name = row.get('label') or str(row.get(identity, ''))
            if number:
                name += f' · {number}'
            prefix = (title, row.get(identity), number)
            if kind == 'fuel':
                values[(*prefix, name + ' · остаток', unit)][day] += Decimal(str(row.get('planned_balance') or 0))
                name += ' · расход'
                day = day[:7]
            values[(*prefix, name, unit)][day] += Decimal(str(row.get(field) or 0))
    return values


def _number(value):
    return format(value.normalize(), 'f').replace('.', ',')


def _period(start, end):
    if len(start) == 7:
        return start[5:] + '.' + start[:4]
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    return (f'{first:%d}–' if first != last else '') + last.strftime('%d.%m.%Y')


def changes(before, after):
    old, new = _metrics(before), _metrics(after)
    sections = defaultdict(list)
    for key in old.keys() | new.keys():
        left, right = old[key], new[key]
        dates = sorted(left.keys() | right.keys())
        # Group equal changes on consecutive days, never across a month boundary.
        def interval(pair):
            index, day = pair
            return day[:7], int(day[-2:]) - index, left.get(day, 0), right.get(day, 0)

        for (_, _, previous, current), group in groupby(enumerate(dates), interval):
            if previous == current:
                continue
            days = [day for _, day in group]
            sections[key[0]].append(dict(name=key[-2], unit=key[-1], start=days[0],
                                         period=_period(days[0], days[-1]),
                                         before=_number(Decimal(previous)), after=_number(Decimal(current))))
    return [(title, sorted(sections[title], key=lambda r: (r['start'], r['name'], r['before'], r['after'])))
            for title in ('Работы', 'Техника', 'Персонал', 'ГСМ') if sections[title]]


def _returns(review):
    from apps.accounts.models import ApprovalRouteEvent

    # A decision may combine several votes into one comment attributed to the
    # first voter. Recover the individual reasons for those stages only.
    events = defaultdict(list)
    for event in ApprovalRouteEvent.objects.filter(
        instance__company_id=review.company_id, instance__process='GPR',
        instance__document_type='planning.GlobalPlanVersion', instance__document_id=str(review.version_id),
        instance__round=review.number, event='RETURN', stage__isnull=False,
    ).select_related('stage', 'actor'):
        events[event.stage.code].append(event)
    reasons = []
    for decision in review.decisions.filter(action='REJECT').order_by('pk'):
        votes = events[decision.section]
        section = decision.get_section_display()
        if len(votes) > 1:
            for vote in votes:
                name = vote.actor.full_name if vote.actor else 'Пользователь удалён'
                reasons.append((name, section, vote.comment))
        else:
            reasons.append((decision.actor_name, section, decision.comment))
    return reasons


def resubmission(task):
    if not task.review_id or not task.version_id or task.version.approval_round < 2:
        return None
    review = task.review
    if review.version_id != task.version_id or review.number < 2:
        return None
    previous = task.version.review_rounds.filter(number=review.number - 1).first()
    if not previous:
        return None
    reasons = _returns(previous)
    if not reasons:
        return None
    available = bool(previous.snapshot and review.snapshot)
    return dict(number=review.number, previous=previous.number, reasons=reasons, available=available,
                sections=changes(previous.snapshot, review.snapshot) if available else [])
