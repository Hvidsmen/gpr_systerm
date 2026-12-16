"""Verified ZUP timesheet source, import and approval availability."""
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.resources.models import Employee
from .models import OneCDiagnosticRun, ZupTimesheetEntry


IMPORT_KEYS = ('positions_import', 'employees_import', 'timesheets_import', 'uat_discovery', 'uat_import')
PRESENT_CODES = {'Я', 'Н', 'РВ', 'С', 'К', 'ВМ', 'Ф', 'ПН'}
ABSENCE_CODES = {'В', 'ОВ', 'ОТ', 'ОД', 'ДО', 'Б', 'Т', 'ОЖ', 'Р', 'ПР', 'НН', 'НБ', 'ЗБ', 'РП', 'МВ', 'МВХ', 'МОВ'}
ABSENCE_WORDS = (
    'выходн', 'отпуск', 'болез', 'больнич', 'неяв', 'прогул', 'отсутств',
    'декрет', 'простой', 'донор', 'отстран', 'неоплач', 'межвахт', 'нетрудоспособ',
)
PRESENCE_WORDS = ('явка', 'работа', 'ночн', 'сверхуроч', 'командиров', 'вахтов')


def _normalized(value):
    return re.sub(r'[^0-9a-zа-я]', '', str(value or '').casefold().replace('ё', 'е'))


def diagnostic(connection):
    query = connection.runs.filter(
        status='DONE', server=connection.server, database=connection.database,
    )
    for key in IMPORT_KEYS:
        query = query.exclude(**{f'report__has_key': key})
    return query.order_by('-created_at', '-pk').first()


def _report(connection, run=None):
    run = run or diagnostic(connection)
    if not run:
        return {}, {}
    report = run.report or {}
    labels = dict(report.get('metadata_labels') or {})
    if (connection.metadata_server, connection.metadata_database) == (connection.server, connection.database):
        for key, manual in (connection.metadata_labels or {}).items():
            previous = labels.get(key, {})
            labels[key] = {
                **previous, **manual,
                'columns': {**previous.get('columns', {}), **manual.get('columns', {})},
            }
    return report, labels


def source_mapping(connection, run=None):
    """Resolve one unambiguous timesheet register from decoded 1C metadata."""
    report, labels = _report(connection, run)
    schema = defaultdict(dict)
    for field in report.get('schema') or []:
        table = f"{field.get('schema', 'dbo')}.{field.get('table', '')}"
        schema[table][field.get('column')] = str(field.get('type') or '').lower()
    candidates = []
    for table, label in labels.items():
        # 1C also labels service tables (DlK, BfK, totals and change logs)
        # with the parent register's name and a subset of its columns.
        if not re.fullmatch(r'_(?:AccumRg|InfoRg)[0-9]+', table.rsplit('.', 1)[-1], re.I):
            continue
        logical = _normalized(label.get('name'))
        if 'табел' not in logical or not any(word in logical for word in ('времен', 'учет', 'учетн')):
            continue
        physical = schema.get(table, {})
        if not physical:
            continue
        columns = label.get('columns') or {}
        references = label.get('references') or {}

        def find(predicate, *, refs=False):
            result = []
            for column, title in columns.items():
                name = _normalized(title)
                if column not in physical or name.startswith('удалить') or not predicate(name):
                    continue
                if refs and not column.endswith(('RRef', 'RRRef', '_RRRef')):
                    continue
                result.append(column)
            return result

        employees = find(lambda name: name in {'сотрудник', 'сотрудники'} or name.endswith('сотрудник'), refs=True)
        linked_employees = [column for column in employees if 'dbo._Reference297' in references.get(column, [])]
        if len(linked_employees) == 1:
            employees = linked_employees
        dates = find(lambda name: name in {'дата', 'день', 'дататабеля', 'датаучета', 'датапериода'} or
                     ('дата' in name and not any(word in name for word in ('начала', 'окончания', 'документа'))))
        dates = [col for col in dates if physical[col] in ('', 'date', 'datetime', 'datetime2', 'smalldatetime')]
        if len(dates) > 1 and '_Period' in dates:
            dates.remove('_Period')
        if not dates and '_Period' in physical:
            dates = ['_Period']
        kinds = find(lambda name: ('вид' in name and 'врем' in name) or 'видиспользования' in name, refs=True)
        hours = find(lambda name: 'час' in name and not any(word in name for word in ('норм', 'ставк', 'тариф')))
        days = find(lambda name: name in {'дни', 'дней', 'количестводней'})
        # Binary flags like ПереходящаяЧастьСмены also contain «час».
        numeric = {'', 'numeric', 'decimal', 'float', 'real', 'int', 'smallint', 'tinyint', 'bigint'}
        hours = [col for col in hours if physical[col] in numeric]
        days = [col for col in days if physical[col] in numeric]
        if len(employees) != 1 or len(dates) != 1 or not (kinds or hours or days):
            continue
        if len(kinds) > 1 or len(hours) > 1 or len(days) > 1:
            continue
        kind = kinds[0] if kinds else ''
        targets = references.get(kind, []) if kind else []
        kind_target = targets[0] if len(targets) == 1 and targets[0] in schema else ''
        kind_fields = labels.get(kind_target, {}).get('columns') or {}
        letters = [col for col, title in kind_fields.items()
                   if _normalized(title) == 'буквенныйкод' and col in schema.get(kind_target, {})]
        kind_code = letters[0] if len(letters) == 1 else (
            '_Code' if kind_target and '_Code' in schema[kind_target] else '')
        score = 0
        if logical.startswith('регистрсведений'): score += 30
        if logical.startswith('регистрнакопления'): score += 25
        if 'данныетабельногоучета' in logical: score += 20
        if 'сотрудник' in logical: score += 10
        if linked_employees: score += 20
        if kind: score += 8
        if hours: score += 5
        candidates.append((score, {
            'table': table, 'source_name': label.get('name', table),
            'employee_column': employees[0], 'date_column': dates[0],
            'kind_column': kind, 'hours_column': hours[0] if hours else '',
            'days_column': days[0] if days else '', 'kind_table': kind_target,
            'active_column': '_Active' if '_Active' in physical else '',
            'record_kind_column': '_RecordKind' if '_RecordKind' in physical else '',
            'kind_code_column': kind_code,
            'kind_name_column': '_Description' if kind_target and '_Description' in schema[kind_target] else '',
        }))
    if not candidates:
        return None
    candidates.sort(key=lambda row: row[0], reverse=True)
    if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
        return None
    return candidates[0][1]


def source_confirmed(connection, run=None):
    return bool(source_mapping(connection, run))


def source_hint(connection, run=None):
    report, labels = _report(connection, run)
    matches = [label.get('name', key) for key, label in labels.items() if 'табел' in _normalized(label.get('name'))]
    if matches:
        return 'Найдены, но не удалось однозначно определить поля: ' + '; '.join(matches[:5])
    if report:
        return 'В прочитанных метаданных нет регистра с названием «Табель…». Обновите диагностику ЗУП.'
    return 'Сначала выполните диагностику структуры ЗУП.'


def _decimal(value, field):
    if value in (None, ''):
        return Decimal('0')
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValidationError(f'Некорректное значение «{field}» в табеле ЗУП.')
    if not result.is_finite() or abs(result) > 10000:
        raise ValidationError(f'Некорректное значение «{field}» в табеле ЗУП.')
    return result


def _present(code, name, hours, days):
    code = str(code or '').strip().upper()
    text = _normalized(name)
    if code in ABSENCE_CODES or any(word in text for word in ABSENCE_WORDS):
        return False
    if code in PRESENT_CODES or any(word in text for word in PRESENCE_WORDS):
        return hours > 0 or days > 0 or bool(code)
    return hours > 0 or days > 0


@transaction.atomic
def apply_timesheets(run, report):
    if report.get('timesheets_import') is not True or report.get('timesheets_version') != 1:
        raise ValidationError('Обработчик 1С вернул неподдерживаемый формат табеля. Изменения не внесены.')
    if report.get('limited'):
        raise ValidationError('Табель превысил лимит строк. Уменьшите период загрузки; изменения не внесены.')
    try:
        start = date.fromisoformat(report.get('from_date', ''))
        end = date.fromisoformat(report.get('to_date', ''))
    except (TypeError, ValueError):
        raise ValidationError('Обработчик 1С вернул некорректный период табеля.')
    if end < start or (end - start).days > 400:
        raise ValidationError('Некорректный или слишком большой период табеля.')
    rows = report.get('timesheets')
    if not isinstance(rows, list) or not rows:
        source = str(report.get('source_table') or '')[:180]
        column = str(report.get('date_column') or '')[:100]
        details = [f'ЗУП не вернула строк табеля с {start:%d.%m.%Y} по {end:%d.%m.%Y}.']
        if source:
            details.append(f'Источник — {source}' + (f' ({column}).' if column else '.'))
        if report.get('inactive_only'):
            details.append('За период есть только неактивные записи.')
        elif report.get('last_date'):
            details.append(f"Последняя активная запись — {report['last_date']}.")
        elif 'last_date' in report:
            details.append('В регистре нет активных записей с датой.')
        details.append('Старые данные сохранены.')
        raise ValidationError(' '.join(details))
    if len(rows) > 500000:
        raise ValidationError('Табель превысил лимит 500 000 строк. Изменения не внесены.')
    source = str(report.get('source_table') or '')[:180]
    grouped = defaultdict(lambda: {'hours': Decimal('0'), 'days': Decimal('0'), 'code': '', 'name': ''})
    refs = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValidationError('Некорректная строка табеля ЗУП.')
        ref = str(row.get('employee_ref') or '').lower()
        if not re.fullmatch(r'[0-9a-f]{32}', ref) or int(ref, 16) == 0:
            raise ValidationError('Некорректная ссылка сотрудника в табеле ЗУП.')
        try:
            day = date.fromisoformat(str(row.get('date') or ''))
        except ValueError:
            raise ValidationError('Некорректная дата в табеле ЗУП.')
        if day < start or day > end:
            raise ValidationError('Строка табеля находится вне заявленного периода.')
        direction = row.get('direction', 1)
        if direction not in (-1, 1, '-1', '1'):
            raise ValidationError('Некорректный вид движения табеля ЗУП.')
        direction = int(direction)
        code = str(row.get('time_code') or '').strip()[:30]
        name = str(row.get('time_name') or '').strip()[:250]
        kind_ref = str(row.get('kind_ref') or '').lower()
        if kind_ref and not re.fullmatch(r'[0-9a-f]{32}', kind_ref):
            raise ValidationError('Некорректная ссылка вида времени в табеле ЗУП.')
        source_key = (kind_ref or code.upper() or _normalized(name) or 'WORK')[:100]
        item = grouped[(ref, day, source_key)]
        item['hours'] += direction * _decimal(row.get('hours'), 'часы')
        item['days'] += direction * _decimal(row.get('days'), 'дни')
        item['code'] = item['code'] or code
        item['name'] = item['name'] or name
        refs.add(ref)
    employees = {row.zup_ref: row for row in Employee.objects.filter(
        company_id=run.connection.company_id, zup_ref__in=refs,
    )}
    entries = []
    unmatched = set()
    for (ref, day, source_key), values in grouped.items():
        employee = employees.get(ref)
        if not employee:
            unmatched.add(ref)
            continue
        hours = max(values['hours'], Decimal('0'))
        days = max(values['days'], Decimal('0'))
        entries.append(ZupTimesheetEntry(
            company_id=run.connection.company_id, employee=employee, date=day,
            source_key=source_key, time_code=values['code'], time_name=values['name'],
            hours=hours, days=days,
            is_present=_present(values['code'], values['name'], hours, days),
            source_table=source, import_run=run,
        ))
    if not entries:
        raise ValidationError('Ни одна строка табеля не связана с загруженными сотрудниками ЗУП. Старые данные сохранены.')
    ZupTimesheetEntry.objects.filter(
        company_id=run.connection.company_id, date__range=(start, end),
    ).delete()
    ZupTimesheetEntry.objects.bulk_create(entries, batch_size=2000)
    result = {
        'from_date': start.isoformat(), 'to_date': end.isoformat(),
        'source_rows': len(rows), 'entries': len(entries),
        'employees': len({row.employee_id for row in entries}),
        'present_entries': sum(row.is_present for row in entries),
        'unmatched_employees': len(unmatched), 'source_table': source,
        'date_column': report.get('date_column', ''), 'date_offset': report.get('date_offset'),
    }
    from apps.audit.models import AuditLog
    AuditLog.objects.create(
        user=run.created_by, action='UPDATE', entity_type='accounts.ZupTimesheetEntry',
        entity_id=str(run.pk), new_value=result,
        comment='Загрузка табеля рабочего времени из ЗУП',
    )
    return result


def coverage_run(company, day):
    runs = OneCDiagnosticRun.objects.filter(
        connection__company=company, status='DONE', report__timesheets_import=True,
    ).order_by('-finished_at', '-created_at')[:50]
    for run in runs:
        try:
            start = date.fromisoformat(run.report.get('from_date', ''))
            end = date.fromisoformat(run.report.get('to_date', ''))
        except (TypeError, ValueError):
            continue
        if start <= day <= end:
            return run
    return None


def attendance_state(company, day, employee_ids=()):
    run = coverage_run(company, day)
    ids = {pk for pk in employee_ids if pk}
    if not run:
        return {'loaded': False, 'run': None, 'present': set(), 'recorded': set()}
    query = ZupTimesheetEntry.objects.filter(company=company, date=day)
    if ids:
        query = query.filter(employee_id__in=ids)
    recorded = set(query.values_list('employee_id', flat=True))
    present = set(query.filter(is_present=True).values_list('employee_id', flat=True))
    return {'loaded': True, 'run': run, 'present': present, 'recorded': recorded}
