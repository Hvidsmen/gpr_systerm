"""Resource GPR with numbered works, facility breakdowns and a final resource register."""
import re
from calendar import monthrange
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP

from django.core.exceptions import ValidationError

from .gpr_excel import norm, number, text

UZA = re.compile(r'^уза\s*(?:№|no\.?)?\s*(\d+)\b', re.I)


def facility(value):
    match = UZA.fullmatch(text(value).rstrip('.'))
    return f'УЗА {int(match[1])}' if match else text(value)


def parse_rows(rows, config, dates, warnings):
    name, unit, kind = config['name'], config['unit'], config['type']
    if kind is None or config['layout'] != 'mixed':
        raise ValidationError('Для ресурсного ГПР нужен лист с колонками «Вид ресурса» и «Наименование».')
    footer = next((i for i in reversed(range(len(rows))) if 'технические ресурсы' in norm(rows[i][name])), None)
    if footer is None:
        raise ValidationError('Не найден итоговый блок «Технические ресурсы».')
    if footer <= config['row'] + 1 or any(len(row) <= max(7, dates[-1][0]) for row in rows[config['row']:]):
        raise ValidationError('Проверьте структуру листа и столбцы месячных объёмов.')
    days = rows[config['row'] + 1]
    spans = {}
    for col, day in config['dates']:
        length = monthrange(day.year, day.month)[1]
        if list(days[col:col + length]) == list(range(1, length + 1)):
            spans[col] = length
    result = []
    parent = None
    summaries = {}
    group = 'Техника'
    for index in range(config['row'] + 1, len(rows)):
        row = rows[index]
        label = text(row[name])
        if not label:
            continue
        resource = norm(row[kind])
        meta = {}
        if index > footer:
            if resource not in ('техника', 'персонал'):
                if norm(label) == 'итого':
                    break
                group = 'Персонал' if norm(label) == 'людские ресурсы' else label.rstrip(':')
                continue
            category = 'labor' if resource == 'персонал' else 'equipment'
            section = group
            symbol = 'чел.' if category == 'labor' else 'ед.'
        else:
            if index == footer or resource or not isinstance(row[unit], str) or not text(row[unit]):
                parent = None
                continue
            category, section, symbol = 'work', 'Линейная часть', text(row[unit])
            if text(row[0]):
                parent = None
                following = rows[index + 1]
                if (not text(following[0]) and not text(following[kind]) and
                        text(following[unit]) == symbol and UZA.fullmatch(text(following[name]))):
                    parent = (label, symbol, index + 1)
                    summaries[index + 1] = row
                    continue
                prefix = UZA.match(label)
                if prefix and label[prefix.end():].startswith(('.', ' -', ' —')):
                    meta['original'] = label
                    section = facility(prefix[0])
                    label = label[prefix.end():].lstrip('. -—')
                    meta['facility'] = section
            elif parent and UZA.fullmatch(label):
                label, expected, meta['parent_row'] = parent
                if symbol != expected:
                    raise ValidationError(f'Строка {index + 1}. Единица УЗА отличается от общей работы.')
                section = meta['facility'] = facility(row[name])
            else:
                continue
        start = len(result)
        for column, (col, month) in enumerate(dates):
            raw = row[col]
            note = ''
            try:
                if category == 'work' and (raw is None or raw == '') and col in spans:
                    values = [Decimal(str(v)) for v in row[col+1:col+spans[col]]
                              if type(v) in (int, float)]
                    if any(v < 0 for v in values):
                        raise ValidationError('Отрицательный дневной объём.')
                    raw = sum(values, Decimal(0))
                    note = 'Сумма по дням'
                if category == 'work' and isinstance(raw, str) and re.search('[а-яА-Я]', raw):
                    warnings.append(f'Строка {index+1}, {month:%m.%Y}. Текст «{raw}» пропущен.')
                    continue
                value = number(raw, count=category == 'equipment')
                if not value:
                    continue
                if category == 'labor':
                    rounded = value.to_integral_value(rounding=ROUND_CEILING)
                    if value != rounded:
                        note = f'Округлено вверх с {value} до {rounded}'
                    value = number(rounded, count=True)
                if category == 'work':
                    rounded = value.quantize(Decimal('.001'), rounding=ROUND_HALF_UP)
                    if not rounded:
                        raise ValidationError('Объём меньше точности ГПР.')
                    value = rounded
            except ValidationError as exc:
                raise ValidationError(f'Строка {index+1}, {month:%m.%Y}. {exc.messages[0]}') from exc
            result.append(dict(kind=category, name=label, section=section, unit=symbol, quantity=str(value),
                               month=month.isoformat(), column=column, row=index+1, note=note, **meta))
        if category == 'work':
            total = sum(Decimal(e['quantity']) for e in result[start:])
            if not total:
                warnings.append(f'Строка {index+1}. «{label}» без месячных объёмов пропущена.')
            elif type(row[7]) in (int, float) and total > Decimal(str(row[7])) + Decimal('.001'):
                warnings.append(f'Строка {index+1}. План {total} превышает остаток {row[7]} {symbol}. Проверьте объёмы.')
    for parent_row, source in summaries.items():
        for column, (col, month) in enumerate(dates):
            if type(source[col]) not in (int, float):
                continue
            expected = Decimal(str(source[col]))
            details = sum(Decimal(e['quantity']) for e in result
                          if e.get('parent_row') == parent_row and e['column'] == column)
            if abs(expected - details) > Decimal('.001'):
                warnings.append(f'Строка {parent_row}, {month:%m.%Y}. Итог работы {expected}, '
                                f'сумма по УЗА {details}. Загружаются только объёмы по УЗА.')
    return result
