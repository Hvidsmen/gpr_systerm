"""One meeting sheet, either a draft schedule month or dated external facts."""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from urllib.parse import urlencode

from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.template.response import TemplateResponse
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from apps.production.dispatch import sections_for, record_section_change
from apps.production.dispatch_models import ProductionEntryDay, WorkFactClaim
from apps.production.edit_lock import require_available, session_value
from apps.production.forms import ObjectDateForm
from apps.production.meeting_import import fact_identity
from apps.production.models import (
    DailyFact, LaborFact, EquipmentFact, FactSectionDay, EmployeeActivity, EquipmentActivity,
)
from apps.resources.models import Brigade, EquipmentType
from apps.resources.external_catalog import external_resource
from apps.resources.position_catalog import position_key
from apps.works.models import ProjectWork
from core.fact_edit_window import require_fact_day
from core.fact_history import history_actor
from core.permissions import (
    PLAN_ROLES, require_day_entry, require_roles, scope_queryset, require_planning_object, role_code,
)
from .daily_schedule import bounds
from .daily_schedule_table import locked, save_table, add_entry
from .meeting_import import meeting_book, parse_sheet
from .models import DailySchedule, DailyScheduleEntry, SubobjectWorkOrigin
from .smg_mapping_memory import remember_choices
from .suzun_excel import UZA, facility
from .suzun_mapping import review, KINDS, resource_label

SALT = 'smg.sheet.v1'
SECTIONS = {'work': 'works', 'labor': 'labor', 'equipment': 'mechanization'}
FACT_LABELS = {'work': 'Работы', 'labor': 'Должности', 'equipment': 'Техника'}
FACT_FIELDS = {'work': 'actual_quantity', 'labor': 'actual_workers', 'equipment': 'actual_count'}


def fact_url(obj, day, section):
    return reverse('production:fact_day_workspace') + '?' + urlencode(dict(
        construction_object=obj.pk, date=day, section=section,
    ))


def fact_period(data, default_day):
    if 'start' not in data and 'end' not in data:
        return default_day, default_day
    try:
        start = date.fromisoformat(data.get('start', ''))
        end = date.fromisoformat(data.get('end', ''))
    except ValueError:
        raise ValidationError('Укажите начало и конец периода загрузки факта.')
    if end < start:
        raise ValidationError('Конец периода не может быть раньше начала.')
    return start, end


def inherited_work_scope(obj, schedule, dates, include_inherited):
    """Limit existing local copies to the works/items used by this contractor.

    An empty set hides a copy. Works absent from the mapping are ordinary
    object catalogue entries, available even before their first SMG.
    """
    if not obj.is_external or not dates:
        return {}, False
    origins = dict(SubobjectWorkOrigin.objects.filter(
        company=obj.company, local_work__section__construction_object=obj,
    ).values_list('local_work_id', 'source_work__section__construction_object__project_id'))
    # A reassigned object can retain links to the old project. Even expanding
    # the list must not make those works available for the new project.
    current = {pk for pk, project in origins.items() if project == obj.project_id}
    if include_inherited or not current:
        return {pk: set() for pk in origins.keys() - current}, bool(current)

    scope = {pk: set() for pk in origins}
    if schedule:
        entries = schedule.entries.filter(kind='work')
    else:
        months = {date.fromisoformat(value).replace(day=1) for value in dates}
        entries = DailyScheduleEntry.objects.filter(
            schedule__company=obj.company, schedule__construction_object=obj, kind='work',
            schedule__month__in=months, schedule__status='APPLIED', schedule__is_archived=False,
        )
        recorded = DailyFact.objects.filter(
            company=obj.company, project_work__section__construction_object=obj, date__in=dates,
        ).values_list('project_work_id', 'work_item_id')
        for work_id, item_id in recorded:
            if work_id in current:
                scope[work_id].add(item_id)
    for metadata in entries.values_list('metadata', flat=True):
        work_id = metadata.get('id')
        if work_id in current:
            scope[work_id].add(None)
            scope[work_id].update(item['id'] for item in metadata.get('items', []))
    return scope, True


def read_sheet(sheet, start, end, facts, kinds):
    result = parse_sheet(sheet, start, end, 'maximum', facts=facts, daily=True)
    if result['errors']:
        raise ValidationError(result['errors'][:10])
    entries = []
    for row in result['entries']:
        if row['kind'] not in kinds:
            continue
        # A row's field names and aggregation keys must distinguish e.g. 01.01
        # and 01.02. Retain the existing day numbers for a single month.
        column = (date.fromisoformat(row['month']) - start.replace(day=1)).days + 1
        row.update(column=column, note='', equipment_number='')
        if row['kind'] == 'work':
            if UZA.fullmatch(row['name']) and row['section']:
                place = facility(row['name'])
                row.update(name=row['section'], section=place, facility=place)
            if facts:
                qty = Decimal(row['quantity'])
                rounded = qty.quantize(Decimal('.001'), rounding=ROUND_HALF_UP)
                row['quantity'] = str(rounded)
                if rounded != qty:
                    row['note'] = f'Округлено с {qty}'
        entries.append(row)
    if len(entries) + 4 * len({r['row'] for r in entries}) > 24000:
        raise ValidationError('Слишком много ячеек. Загрузите разделы по отдельности.')
    # Sign the intersection, so an unchecked or absent section cannot be
    # selected later by changing form fields on the confirmation page.
    fact_kinds = sorted(set(kinds).intersection(result.get('fact_grids', ()))) if facts else []
    if not entries and not fact_kinds:
        raise ValidationError('На листе нет заполненных данных для выбранных дат и разделов. Проверьте лист и даты.')
    return dict(daily=True, facts=facts, sheet=sheet.title, entries=entries, warnings=result['warnings'],
                fact_kinds=fact_kinds)


def stamp(obj, dates, schedule):
    if schedule:
        data = [schedule.locked_before, list(schedule.entries.order_by('pk').values_list('pk','revision'))]
    else:
        scope = dict(company=obj.company, construction_object=obj, date__in=dates)
        works = DailyFact.objects.filter(
            company=obj.company, project_work__section__construction_object=obj, date__in=dates,
        )
        sets = [
            (works, 'actual_quantity'),
            (LaborFact.objects.filter(**scope), 'actual_workers'),
            (EquipmentFact.objects.filter(**scope), 'actual_count'),
            (FactSectionDay.objects.filter(**scope), 'revision'),
            (ProductionEntryDay.objects.filter(**scope), 'revision'),
        ]
        data = [list(q.order_by('pk').values_list('pk', 'date', 'updated_at', field)) for q, field in sets]
    return sha256(repr(data).encode()).hexdigest()


def write_plan(user, schedule, rows):
    entries = {}
    for entry in schedule.entries.all():
        if entry.kind == 'work':
            target = entry.metadata.get('id')
        elif entry.kind in ('equipment', 'labor') and entry.rows:
            target = entry.rows[0].get('brigade_id' if entry.kind == 'labor' else 'equipment_type_id')
        else:
            continue
        key = entry.kind, target
        entries[key] = None if key in entries else entry
    changes = {}
    for row in rows:
        kind = row['kind']
        key = kind, row.get('parent_id', row['target_id'])
        if key not in entries:
            field, model = {'work': ('work', ProjectWork), 'labor': ('brigade', Brigade),
                            'equipment': ('equipment', EquipmentType)}[kind]
            target = model.objects.get(company=user.company, pk=key[1])
            entries[key] = add_entry(user, schedule, {field: target, 'kind': kind, 'rate': 0, 'add_crew': False})
        entry = entries[key]
        if not entry:
            raise ValidationError(f"Строка {row['row']} соответствует нескольким позициям СМГ. Уточните выбор.")
        item = row['target_id'] if row['target_type'] == 'item' else None
        if item and not any(i['id'] == item for i in entry.metadata['items']):
            raise ValidationError(f"Строка {row['row']} · добавьте подработу в состав работы СМГ или пропустите строку.")
        change = changes.setdefault(entry.pk, dict(id=entry.pk, revision=entry.revision, changes=[]))
        change['changes'].append(dict(date=row['month'], item_id=item, value=row['quantity'],
                                      field='quantity' if kind == 'work' else 'planned_count'))
    # Adding equipment can synchronize dependent rows within this transaction.
    revisions = dict(schedule.entries.filter(pk__in=changes).values_list('pk','revision'))
    for pk, change in changes.items():
        change['revision'] = revisions[pk]
    return save_table(user, schedule, list(changes.values()))['warnings']


def existing_facts(obj, start, end, kind):
    """Lock quantities only. SQL Server supports row locks but not FOR UPDATE OF."""
    scope = dict(company=obj.company, date__range=(start, end))
    if kind == 'work':
        records = DailyFact.objects.filter(
            **scope, project_work__section__construction_object=obj,
        ).exclude(actual_quantity=0).select_related(
            'project_work__section', 'project_work__complex_object', 'work_item',
        ).order_by('project_work_id', 'work_item_id', 'operational_key', 'date', 'pk')
    elif kind == 'labor':
        records = LaborFact.objects.filter(
            **scope, construction_object=obj, actual_workers__gt=0,
        ).select_related('brigade').order_by('brigade_id', 'date', 'pk')
    else:
        records = EquipmentFact.objects.filter(
            **scope, construction_object=obj, equipment__isnull=True, equipment_number='', actual_count__gt=0,
        ).select_related('equipment_type').order_by('equipment_type_id', 'date', 'pk')
    if connection.features.has_select_for_update_of:
        return records.select_for_update(of=('self',))
    return records.select_for_update()


def fact_target(kind, fact):
    if kind == 'labor':
        return 'labor', fact.brigade_id
    if kind == 'equipment':
        return 'equipment', fact.equipment_type_id
    if fact.operational_key:
        return 'operational', fact.operational_key
    if fact.work_item_id:
        return 'item', fact.work_item_id
    return 'work', fact.project_work_id


def fact_replacement(obj, start, end, result, token, dates, replace_kinds):
    """Rebuild missing cells from the signed period, never from posted fact IDs."""
    incoming = {(r['target_type'], r['target_id'], r['month']): Decimal(r['quantity'])
                for r in result['resolved']}
    counts = Counter(r['kind'] for r in result['resolved'])
    skipped = {line['skipped_target'] for line in result['lines'] if line.get('skipped_target')}
    # Skipping an entire section must not be interpreted as an empty sheet.
    all_skipped = {line['kind'] for line in result['lines']} - {
        line['kind'] for line in result['lines'] if not line['skip']
    }
    zeros, summary, identities = [], [], []
    for kind, label in FACT_LABELS.items():
        if kind not in replace_kinds:
            continue
        if kind in all_skipped:
            summary.append(dict(label=label, skipped=True))
            continue
        before = len(zeros)
        for fact in existing_facts(obj, start, end, kind):
            target = fact_target(kind, fact)
            if target in skipped or (*target, fact.date.isoformat()) in incoming:
                continue
            value = getattr(fact, FACT_FIELDS[kind])
            zeros.append(dict(kind=kind, label=label, month=fact.date.isoformat(), quantity='0',
                              zero_fact=fact, previous=value))
            identities.append((target, fact.pk, fact.date, value, fact.updated_at,
                               getattr(fact, 'reported_by_id', None)))
        summary.append(dict(label=label, incoming=counts[kind], zeros=len(zeros) - before))

    # Include days without a single populated Excel cell in the confirmation.
    extra_dates = {row['month'] for row in zeros} - set(dates)
    state = (
        token, sorted(replace_kinds), sorted(all_skipped), sorted(incoming.items()), sorted(skipped),
        identities, stamp(obj, extra_dates, None) if extra_dates else '',
    )
    signature = signing.Signer(salt=SALT + '.replace-facts').signature(sha256(repr(state).encode()).hexdigest())
    return zeros, summary, signature


def write_day(request, obj, day, rows, replace, replace_kinds=()):
    user = request.user
    require_fact_day(user, day)
    scope = dict(company=user.company, construction_object=obj, date=day)
    kinds = {r['kind'] for r in rows}
    if 'work' in kinds:
        claim = request.POST.get(f'claim_session_{day.isoformat()}')
        session = {'claim_session': claim} if claim else request.POST
        require_available(user, obj, day, session)
        if 'work' in replace_kinds:
            reserved = set(WorkFactClaim.objects.filter(
                **scope, expires_at__gt=timezone.now(),
            ).exclude(dispatcher=user, session_key=session_value(session)).values_list('work_id', 'work_item_id'))
    if 'labor' in kinds and EmployeeActivity.objects.filter(**scope).exists():
        raise ValidationError('Есть поимённый факт. Пропустите строки персонала.')
    if 'equipment' in kinds and (EquipmentActivity.objects.filter(**scope).exists()
            or EquipmentFact.objects.filter(**scope, equipment__isnull=False).exists()
            or EquipmentFact.objects.filter(**scope).exclude(equipment_number='').exists()):
        raise ValidationError('Есть факт по конкретным машинам. Пропустите строки техники.')
    previous = {}
    if 'labor' in kinds:
        previous['labor'] = list(LaborFact.objects.filter(**scope).values('brigade_id', 'actual_workers'))
    if 'equipment' in kinds:
        previous['mechanization'] = list(EquipmentFact.objects.filter(**scope).values('equipment_type_id', 'actual_count'))
    changed = set()
    authors = set()
    written = 0
    for row in rows:
        if 'zero_fact' in row:
            # Already locked. Keep the specific record, including manual work identities.
            fact = row['zero_fact']
            model, field = type(fact), FACT_FIELDS[row['kind']]
        else:
            model, lookup, field = fact_identity(obj, row)
            if model == DailyFact:
                lookup['operational_key'] = None
            fact = model.objects.select_for_update().filter(company=user.company, **lookup).first()
            if fact and not replace and row['kind'] not in replace_kinds:
                row['kept'] = True
                continue
            if not fact:
                fact = model(company=user.company, **lookup)
        value = Decimal(row['quantity'])
        if model == DailyFact:
            if fact.reported_by_id and fact.reported_by_id != user.pk and role_code(user) == 'DISPATCHER':
                raise ValidationError('Нельзя заменить факт другого диспетчера.')
            fact.reported_by_id = fact.reported_by_id or user.pk
        if fact.pk and getattr(fact, field) == value:
            continue
        if model == DailyFact:
            if 'work' in replace_kinds and not fact.operational_key and (fact.project_work_id, fact.work_item_id) in reserved:
                raise ValidationError('Работу сейчас редактируют в другой сессии. Повторите загрузку позже.')
            authors.add(fact.reported_by_id)
        setattr(fact, field, value.quantize(Decimal('.001')) if model == DailyFact else int(value))
        fact.full_clean(exclude=['actual_value'] if model == DailyFact else [])
        fact.save()
        changed.add(SECTIONS[row['kind']])
        written += 1
    if 'works' in changed:
        ProductionEntryDay.objects.filter(**scope, dispatcher_id__in=authors).update(
            confirmed_at=None, revision=F('revision') + 1,
        )
    for section in sorted(changed):
        status, _ = FactSectionDay.objects.select_for_update().get_or_create(**scope, section=section)
        status.confirmed_at = status.confirmed_by = None
        status.save()
        record_section_change(request, obj, day, section, status, previous.get(section, []))
    return written


def write_period(request, obj, rows, replace, *, replace_kinds=()):
    by_day = defaultdict(list)
    for row in rows:
        by_day[date.fromisoformat(row['month'])].append(row)
    total = 0
    for day in sorted(by_day):
        try:
            total += write_day(request, obj, day, by_day[day], replace, replace_kinds)
        except ValidationError as error:
            raise ValidationError([f'{day:%d.%m.%Y} · {message}' for message in error.messages]) from error
    return total


@transaction.atomic
def add_external(user, obj, schedule, payload, data, index):
    entry = next((r for r in payload['entries'] if str(r['row']) == index), None)
    if not obj.is_external or not entry or entry['kind'] not in ('equipment', 'labor'):
        raise PermissionDenied
    if schedule:
        schedule = locked(user, schedule)
        if schedule.construction_object_id != obj.pk or schedule.is_archived:
            raise PermissionDenied
    get_object_or_404(type(obj).objects.select_for_update(), pk=obj.pk, company=user.company, is_external=True)
    type(obj.company).objects.select_for_update().get(pk=obj.company_id)
    kind = entry['kind']
    model = Brigade if kind == 'labor' else EquipmentType
    available = model.objects.filter(company=obj.company, is_external=True, is_active=True, merge_source__isnull=True)
    if kind == 'equipment':
        available = available.filter(parent=None)
    item = external_resource(obj.company, model, data.get(f'external_name_{index}', entry['name']), available.in_bulk())
    label = resource_label(kind, item)
    # Apply to the clicked row and unmapped duplicates, preserving other explicit decisions.
    for row in payload['entries']:
        if row['kind'] != kind or position_key(row['name']) != position_key(entry['name']):
            continue
        field = f"map_{row['row']}"
        if str(row['row']) == index or not (data.get(field) or data.get(f"skip_{row['row']}")):
            data[field] = label
    data.pop(f'skip_{index}', None)
    return item


@login_required
@require_http_methods(['GET', 'POST'])
def import_sheet(request, pk=None):
    user = request.user
    schedule = None
    if pk is not None:
        require_roles(user, PLAN_ROLES)
        schedule = get_object_or_404(scope_queryset(DailySchedule.objects.all(), user),
                                     pk=pk, status='DRAFT', is_archived=False)
        obj = schedule.construction_object
        require_planning_object(user, obj.pk)
        start, end = bounds(schedule.month)
        start = max(start, schedule.locked_before or start)
        allowed = list(SECTIONS)
        back = reverse('planning:daily_schedule_detail', args=[pk])
    else:
        form = ObjectDateForm(request.GET, user=user)
        if not form.is_valid():
            raise Http404
        obj = form.cleaned_data['construction_object']
        require_day_entry(user, obj)
        if not obj.is_external:
            raise PermissionDenied('Загрузка факта доступна только для внешних объектов.')
        start = end = form.cleaned_data['date']
        allowed = [k for k, s in SECTIONS.items() if s in sections_for(user)]
        if not allowed:
            raise PermissionDenied
        section = request.GET.get('section')
        if section not in {SECTIONS[k] for k in allowed}:
            section = SECTIONS[allowed[0]]
        back = fact_url(obj, start, section)
    ctx = dict(object=obj, start=start, end=end, schedule=schedule, back=back,
               kinds=[(k, KINDS[k]) for k in allowed])
    # Bind the original day URL as well as the chosen range to this preview.
    scope = [user.pk, user.company_id, obj.pk, pk, start.isoformat(), end.isoformat()]
    action = request.POST.get('action')
    try:
        if not schedule:
            require_fact_day(user, start)
            if request.method == 'GET' or action == 'preview':
                start, end = fact_period(request.GET if request.method == 'GET' else request.POST, start)
                ctx.update(start=start, end=end)
        if request.method == 'POST':
            data = None
            if action in ('sheets', 'preview'):
                upload = request.FILES.get('file')
                if not upload:
                    raise ValidationError('Выберите файл Excel.')
                with meeting_book(upload) as book:
                    if action == 'sheets':
                        return JsonResponse({'sheets': [dict(name=s.title, hidden=s.sheet_state != 'visible')
                                                       for s in book.worksheets]})
                    title = request.POST.get('sheet')
                    if title not in [s.title for s in book.worksheets]:
                        raise ValidationError('Выберите лист.')
                    kinds = set(request.POST.getlist('kinds')) & set(allowed)
                    if not kinds:
                        raise ValidationError('Выберите разделы для загрузки.')
                    payload = read_sheet(book[title], start, end, not schedule, kinds)
                payload.update(scope=scope, period=[start.isoformat(), end.isoformat()])
            else:
                token = request.POST.get('preview_token', '')
                payload = signing.loads(token, salt=SALT, max_age=3600)
                if payload['scope'] != scope or any(e['kind'] not in allowed for e in payload['entries']):
                    raise PermissionDenied
                if not schedule:
                    if 'period' not in payload:
                        raise signing.BadSignature
                    start, end = map(date.fromisoformat, payload['period'])
                    if ('start' in request.POST or 'end' in request.POST) and fact_period(request.POST, start) != (start, end):
                        raise PermissionDenied
                    ctx.update(start=start, end=end)
                data = request.POST
            dates = sorted({e['month'] for e in payload['entries']})
            if not schedule:
                # Extra days identified by full replacement are also
                # checked by write_day, within the same transaction.
                for value in dates:
                    require_fact_day(user, date.fromisoformat(value))
                query = request.GET.copy()
                query['start'], query['end'] = payload['period']
                ctx['restart_url'] = '?' + query.urlencode()
            if action == 'preview':
                payload['stamp'] = stamp(obj, dates, schedule)
                token = signing.dumps(payload, salt=SALT, compress=True)
            elif (action or '').startswith('external_'):
                index = action.removeprefix('external_')
                data = data.copy()
                ctx['external_index'] = index
                try:
                    item = add_external(user, obj, schedule, payload, data, index)
                    ctx['external_saved'] = item.name
                except ValidationError as exc:
                    ctx['external_error'] = ' '.join(exc.messages)
                except IntegrityError:
                    ctx['external_error'] = 'Не удалось сохранить ресурс. Проверьте название в справочнике.'
            work_dates = {e['month'] for e in payload['entries'] if e['kind'] == 'work'}
            fact_kinds = set(payload.get('fact_kinds', ()))
            if not fact_kinds.issubset(allowed):
                raise PermissionDenied
            # A form opened before the update only offered to replace works.
            # Never expand that choice to people or equipment.
            legacy_works = request.POST.get('replace_works') == 'on'
            replace_all = request.POST.get('replace_all') == 'on'
            if legacy_works:
                has_works = work_dates or payload.get('work_grid') or 'work' in fact_kinds
                if replace_all or schedule or 'work' not in allowed or not has_works:
                    raise PermissionDenied
                fact_kinds = {'work'}
            if replace_all and (schedule or not fact_kinds):
                raise PermissionDenied
            replace_kinds = fact_kinds if replace_all or legacy_works else set()
            ctx.update(replacement_labels=[name for k, name in FACT_LABELS.items() if k in fact_kinds],
                       legacy_works=legacy_works, replacing=bool(replace_kinds))
            include_inherited = request.POST.get('include_inherited') == 'on'
            if action == 'toggle_inherited':
                include_inherited = not include_inherited
            inherited, has_copies = inherited_work_scope(obj, schedule, work_dates, include_inherited)
            ctx.update(has_copies=has_copies, include_inherited=include_inherited, work_dates=sorted(work_dates))
            result = review(user, obj, payload, data, inherited=inherited, replace_kinds=replace_kinds)
            for line in result['lines']:
                if obj.is_external and line['kind'] in ('equipment', 'labor'):
                    line['external_name'] = request.POST.get(f"external_name_{line['row']}", line['name'])
                    line['external_current'] = str(line['row']) == ctx.get('external_index')
                cells = {c['month']: c for c in line['values']}
                line['cells'] = [cells.get(d) for d in dates]
            replace = request.POST.get('replace') == 'on'
            date_format = '%d.%m.%Y' if start.year != end.year else '%d.%m'
            ctx.update(result, token=token, payload=payload, replace=replace,
                       headers=[dict(label=date.fromisoformat(d).strftime(date_format), field=d) for d in dates])
            if (action == 'apply' or replace_kinds and action == 'check') and not result['issues']:
                rows = result['resolved']
                if not rows and not replace_kinds:
                    raise ValidationError('Нет строк для записи.')
                with transaction.atomic():
                    if schedule:
                        schedule = locked(user, schedule)
                    else:
                        get_object_or_404(type(obj).objects.select_for_update(), pk=obj.pk, company=user.company, is_external=True)
                    if stamp(obj, dates, schedule) != payload['stamp']:
                        raise ValidationError('Данные изменились. Загрузите файл заново и проверьте сопоставления.')
                    zeros = []
                    if replace_kinds:
                        zeros, summary, signature = fact_replacement(obj, start, end, result, token, dates, replace_kinds)
                        if not rows and not zeros:
                            raise ValidationError('В выбранных разделах нет значений для замены за этот период.')
                        supplied = request.POST.get('zero_token', '')
                        if action != 'apply' or not constant_time_compare(signature, supplied):
                            work_dates.update(r['month'] for r in zeros if r['kind'] == 'work')
                            ctx.update(zero_facts=[r['zero_fact'] for r in zeros], zero_rows=zeros,
                                       zero_token=signature, replacement_summary=summary, work_dates=sorted(work_dates))
                            if action == 'apply' and supplied:
                                ctx['errors'] = ['Данные изменились. Проверьте обновлённый список перед заменой.']
                            return TemplateResponse(request, 'planning/smg_meeting.html', ctx)
                    if schedule:
                        for warning in write_plan(user, schedule, rows):
                            messages.warning(request, warning)
                        count = len(rows)
                    else:
                        fact_rows = rows + zeros
                        with history_actor(user, reason=f'Импорт факта из Excel · {payload["sheet"]}'):
                            written = write_period(request, obj, fact_rows, replace, replace_kinds=replace_kinds)
                            count = written - len(zeros)
                    remember_choices(user, obj, result['lines'], rows)
                message = f'Лист «{payload["sheet"]}».'
                if rows:
                    message += f' Записано значений — {count} из {len(rows)}.'
                if not schedule:
                    # A sheet may end before the requested period. Open a day
                    # and section that actually contain the reviewed positions.
                    days = {row['month'] for row in fact_rows}
                    last = max(days)
                    sections = [SECTIONS[row['kind']] for row in fact_rows if row['month'] == last]
                    if replace_kinds:
                        message += f' Обнулено прежних значений — {len(zeros)}.'
                    back = fact_url(obj, last, section if section in sections else sections[0])
                    if start != end:
                        message += f' Дней с данными — {len(days)}. Открыт последний день с данными ({date.fromisoformat(last):%d.%m.%Y}).'
                messages.success(request, message)
                return redirect(back)
    except signing.BadSignature:
        ctx['errors'] = ['Проверка устарела. Выберите файл заново.']
    except ValidationError as exc:
        if action == 'sheets':
            return JsonResponse({'error': exc.messages[0]}, status=400)
        ctx['errors'] = exc.messages
    except IntegrityError:
        ctx['errors'] = ['Конфликт записей. Изменения отменены. Проверьте выбранные позиции.']
    return render(request, 'planning/smg_meeting.html', ctx)
