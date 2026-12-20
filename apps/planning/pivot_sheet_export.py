"""Export compact pivot grids without recalculating their totals or ratios."""
from io import BytesIO

from django.http import HttpResponse
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


_HEADER = 3
_BOLD = Font(name="Calibri", size=11, bold=True, color="263C55")
_LIGHT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
_TEAL = PatternFill("solid", fgColor="087F9B")
_BLUE = PatternFill("solid", fgColor="E2EFF8")
_PALE = PatternFill("solid", fgColor="F2F7FB")
_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
_RIGHT = Alignment(horizontal="right", vertical="center")
_LEFT = [Alignment(vertical="center", indent=n, wrap_text=True) for n in range(8)]
_VALUE_WIDTH = 18


def _text(sheet, row, column, value, *, width=1, height=1):
    if width > 1 or height > 1:
        sheet.merge_cells(start_row=row, end_row=row + height - 1,
                          start_column=column, end_column=column + width - 1)
    cell = sheet.cell(row, column, ILLEGAL_CHARACTERS_RE.sub("", "" if value is None else str(value)))
    # Catalogue entries and custom measure names must never execute as formulas.
    cell.data_type = "s"
    return cell


def _headers(sheet, labels, grid):
    for column, label in enumerate(labels, 1):
        cell = _text(sheet, _HEADER, column, label, height=grid["header_depth"])
        cell.font, cell.fill, cell.alignment = _LIGHT, _TEAL, _CENTER

    # A subtotal can span several header rows. Skip its occupied columns when
    # placing subsequent levels, including the final row of measures.
    occupied_until = {}
    for level, cells in enumerate(grid["headers"]):
        number = _HEADER + level
        sheet.row_dimensions[number].height = 36
        column = len(labels) + 1
        for item in cells:
            while occupied_until.get(column, 0) > level:
                column += 1
            width, height = item["colspan"], item["rowspan"]
            cell = _text(sheet, number, column, item["label"], width=width, height=height)
            cell.alignment = _CENTER
            lines = 1 + len(cell.value) // (width * _VALUE_WIDTH - 3)
            dimension = sheet.row_dimensions[number]
            dimension.height = max(dimension.height, min(405, 16 * lines / height))
            if item["kind"] == "grand":
                cell.font, cell.fill = _LIGHT, _TEAL
            else:
                cell.font, cell.fill = _BOLD, _PALE if item.get("measure") else _BLUE
            if height > 1:
                for index in range(column, column + width):
                    occupied_until[index] = level + height
            column += width


def _number_format(unit, value):
    if unit == "%":
        # The pivot engine has already multiplied the ratio by 100.
        return '#,##0.0"%"'
    if unit == "₽":
        return "#,##0.00"
    return "#,##0" if value == int(value) else "#,##0.###"


def _write_sheet(sheet, grid, subtitle):
    hierarchy = grid["view"] == "hierarchy"
    axes = [] if hierarchy else grid["row_labels"]
    labels = [*(axes or ["Наименование"]), "Ед. изм."]
    left = len(labels)
    width = left + grid["column_count"]
    first = _HEADER + grid["header_depth"]
    sheet.freeze_panes = f"{get_column_letter(left + 1)}{first}"
    sheet.print_title_rows = f"1:{first - 1}"
    sheet.print_title_cols = f"A:{get_column_letter(left)}"
    sheet.sheet_view.showGridLines = False
    sheet.sheet_properties.outlinePr.summaryBelow = False
    # Leave room to scroll through the measures even with many frozen axes.
    widths = [62]
    if axes:
        axis_width = min(28, 72 // max(1, len(axes) - 1))
        widths = [axis_width] * (len(axes) - 1) + [38]
    widths.append(16)
    for i, size in enumerate(widths + [_VALUE_WIDTH] * grid["column_count"], 1):
        sheet.column_dimensions[get_column_letter(i)].width = size

    title = _text(sheet, 1, 1, f"Сводная таблица · {sheet.title}", width=width)
    title.font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
    title.fill, title.alignment = _TEAL, _LEFT[1]
    sheet.row_dimensions[1].height = 28
    note = _text(sheet, 2, 1, subtitle, width=width)
    note.fill, note.alignment = _PALE, _LEFT[1]
    sheet.row_dimensions[2].height = 30
    _headers(sheet, labels, grid)
    if not grid["rows"]:
        _text(sheet, first, 1, "Нет данных за выбранный период", width=width)
        return

    for number, row in enumerate(grid["rows"], first):
        depth = min(row["depth"], 7) if hierarchy else 0
        dimension = sheet.row_dimensions[number]
        dimension.outlineLevel = depth
        grand = row["kind"] == "grand"
        summary = grand or row["kind"] == "subtotal" or (hierarchy and not row["leaf"])
        names = list(row["levels"]) if axes else [row["label"]]
        height = 22
        for column, name in enumerate([*names, row["unit"]], 1):
            cell = _text(sheet, number, column, name)
            indent = depth if column == 1 else 0
            cell.alignment = _LEFT[indent]
            chars = widths[column - 1] - 3 * indent - 4
            height = max(height, 16 * (1 + len(cell.value) // chars))
        dimension.height = min(height, 405)
        for column, item in enumerate(row["cells"], left + 1):
            value = item["value"]
            if value is not None:
                cell = sheet.cell(number, column, value)
                cell.alignment = _RIGHT
                cell.number_format = _number_format(item["unit"], value)
        if summary:
            for column in range(1, width + 1):
                cell = sheet.cell(number, column)
                cell.font = _LIGHT if grand else _BOLD
                cell.fill = _TEAL if grand else (_PALE if depth else _BLUE)


def sheet_workbook(sheets, filters, source_note=""):
    period = f"{filters['start']:%d.%m.%Y} — {filters['end']:%d.%m.%Y}"
    subtitle = f"{period} · {source_note}" if source_note else period
    book = Workbook()
    book.remove(book.active)
    for title, grid in sheets:
        _write_sheet(book.create_sheet(title), grid, subtitle)
    stream = BytesIO()
    book.save(stream)
    response = HttpResponse(stream.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="pivot-report.xlsx"'
    return response
