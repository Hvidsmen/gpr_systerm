"""Plan/fact workbook. A shared scope and an independent layout for each sheet."""
import json

from django.core.exceptions import ValidationError

from .pivot_engine import BASE, DEFAULT, FIELDS, validate_config
from .pivot_layout import build_layout
from .pivot_sources import friendly_period


SHEETS = {"works": "Работы", "equipment": "Техника", "labor": "Должности"}
QUANTITY = {key: BASE[key] for key in ("plan", "fact", "delta", "completion")}


def sheet_name(params):
    if params.get("plan_type") == "object":
        return "works"
    selection = params.get("sheet") or params.get("current_sheet")
    if selection in SHEETS or selection == "all":
        return selection
    # Retain saved URLs which explicitly combine sections or include fuel.
    if "sections_set" in params:
        sections = params.getlist("sections")
        return sections[0] if len(sections) == 1 and sections[0] in SHEETS else "all"
    return "works"


def default_layout(sheet):
    axes = ["building", "section", "work"]
    if sheet == "works":
        axes[2:2] = ["complex_object", "package"]
    return {**DEFAULT, "rows": axes, "totals": {**DEFAULT["totals"], "row_levels": axes[:-1]}}


def sheet_fields(sheet):
    if sheet == "works":
        return FIELDS
    return {
        "building": "Объект", "section": "Группа техники" if sheet == "equipment" else "Группа должностей",
        "work": "Вид техники" if sheet == "equipment" else "Должность", "month": "Месяц", "date": "День",
    }


def sheet_layouts(params, sheet, config, preset):
    """The submitted config belongs to the source tab, including on a tab switch."""
    previous = params.get("current_sheet", sheet)
    layouts = {key: default_layout(key) for key in SHEETS}
    try:
        stored = json.loads(params.get("sheet_layouts") or "{}")
        if not isinstance(stored, dict):
            raise ValueError
        for key in SHEETS:
            if key in stored:
                layouts[key] = validate_config(stored[key])
    except (ValueError, TypeError, RecursionError, KeyError) as exc:
        raise ValidationError("Не удалось прочитать настройки листов.") from exc
    if previous in SHEETS and (params.get("config") or preset):
        layouts[previous] = config
    for key in ("equipment", "labor"):
        layout = layouts[key]
        allowed = sheet_fields(key)
        axes = {axis: [field for field in layout[axis] if field in allowed] for axis in ("rows", "columns")}
        measures = [m for m in layout["measures"] if m in QUANTITY or m.startswith("custom_")]
        if not (axes["rows"] or axes["columns"]) or not measures:
            layouts[key] = default_layout(key)
            continue
        totals = dict(layout["totals"])
        for axis, levels in (("rows", "row_levels"), ("columns", "column_levels")):
            totals[levels] = [item for item in totals[levels] if item in axes[axis][:-1]]
        layouts[key] = {**layout, **axes, "measures": measures, "totals": totals}
    return layouts


def format_grid(data, report, config, sheet=None):
    grid = build_layout(data, report, config)
    labels = sheet_fields(sheet) if sheet else FIELDS
    names = {FIELDS[key]: label for key, label in labels.items()}
    grid["row_labels"] = [names.get(label, label) for label in grid["row_labels"]]
    for header in grid["headers"]:
        for cell in header:
            cell["label"] = friendly_period(cell["label"])
    for row in grid["rows"]:
        if row.get("field") in {"Месяц", "День"}:
            row["label"] = friendly_period(row.get("label", ""))
        if row.get("field") in names:
            row["field"] = names[row["field"]]
        row["leaf"] = row["kind"] == "group" and row.get("depth") == len(config["rows"]) - 1
        row["resource_label"] = row.get("indicator", "").split(" · ")[0]
    return grid
