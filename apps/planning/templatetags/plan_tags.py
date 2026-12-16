from django import template

register = template.Library()


@register.filter
def get_daily_plan(plans_by_date, date):
    """Получить дневной план по дате из словаря."""
    if not date:
        return None
    date_str = date.isoformat() if hasattr(date, 'isoformat') else str(date)
    return plans_by_date.get(date_str)


@register.filter
def get_date_total(date_totals, date):
    """Получить итоги по дате из словаря."""
    if not date:
        return {'quantity': 0, 'value': 0}
    date_str = date.isoformat() if hasattr(date, 'isoformat') else str(date)
    return date_totals.get(date_str, {'quantity': 0, 'value': 0})

@register.filter
def get_value(total_by_date, date_str):
    """Получить значение из словаря total_by_date по дате."""
    if not date_str:
        return '—'
    value = total_by_date.get(date_str, 0)
    if value == 0:
        return '—'
    return value


@register.filter
def get_plan(plans_by_date, date_str):
    """Получить план из словаря plans_by_date по дате."""
    if not date_str:
        return None
    return plans_by_date.get(date_str)

@register.filter
def matrix_number(value, kind):
    from decimal import Decimal, ROUND_CEILING
    if value is None:
        return "—"
    value = Decimal(value)
    if kind in ("labor", "equipment"):
        value=value.to_integral_value(rounding=ROUND_CEILING)
    if kind in ("labor", "equipment", "money"):
        return f"{value:,.0f}".replace(",", " ")
    return f"{value:,.3f}".rstrip("0").rstrip(".").replace(",", " ").replace(".", ",")


@register.simple_tag
def month_cells(label, measure):
    """Render a row in one pass, escaping labels and values with format_html."""
    from django.utils.html import format_html, format_html_join
    from django.templatetags.l10n import unlocalize
    from apps.analytics.templatetags.revenue_tags import compact_number

    def cells():
        for index, cell in enumerate(measure['cells']):
            month = cell['month']
            value = '' if cell['value'] is None else unlocalize(cell['value'])
            if cell['editable']:
                control = format_html(
                    '<input type="number" class="form-control form-control-sm" min="0" step="{}" '
                    'data-grid-input value="{}" data-initial="{}" aria-label="{} · {} · {}" placeholder="—">',
                    measure['step'], value, value, label, measure['caption'], f'{month:%m.%Y}')
            else:
                control = format_html('<span data-grid-number>{}</span>', compact_number(cell['value']))
            yield index, month.isoformat(), cell.get('id', ''), cell.get('revision', ''), value, control

    return format_html_join('', '<td data-column="{}" data-month="{}" data-id="{}" '
                            'data-revision="{}" data-value="{}">{}</td>', cells())
