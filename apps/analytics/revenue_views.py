import json
import logging
from time import perf_counter
from calendar import monthrange
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from core.object_tree import options_for
from core.permissions import READ_ROLES, require_roles
from .revenue_filters import RevenueFilterForm
from apps.planning.models import ProjectPlanVersion
from .revenue import build_dashboard, combined_daily, metrics, walk_objects
from .revenue_detail import work_detail
from .revenue_layout import LAYOUTS, layout_rows


RESOURCE_LAYOUTS = {
    "project": ("По проектам", "Проект → Группа → Ресурс", "Все объекты", "Доли по объектам"),
    "resource": ("По ресурсам", "Ресурс → Проект", "Все ресурсы", "Доли по ресурсам"),
    "group": ("Без проекта", "Группа → Ресурс", "Все группы", "Доли по группам"),
}
RESOURCE_KINDS = {
    "labor": ("Должности", "Поиск по должностям и группам", "должностей"),
    "equipment": ("Техника", "Поиск по технике и группам", "техники"),
    "fuel": ("ГСМ", "Поиск по видам ГСМ", "ГСМ"),
}
SEARCH_PARAMS = {"find_work", "find_resource", *(f"find_{kind}" for kind in RESOURCE_KINDS)}
LAYOUT_PARAMS = {"resource_layout", *(f"{kind}_layout" for kind in RESOURCE_KINDS)}


def section_layouts(params):
    # Saved reports with one shared layout still open in that view.
    fallback = params.get("resource_layout", "project")
    return {kind: params.get(f"{kind}_layout", fallback) for kind in RESOURCE_KINDS}


def default_dashboard_objects(objects):
    roots = [obj for obj in objects if obj.parent_id is None and obj.name.strip().casefold() == "ктп"]
    if len(roots) != 1:
        return []
    root = roots[0]
    # The selector may include disabled ancestors between two accessible sites.
    return [
        str(option["value"])
        for option in options_for(objects, selected=root.pk)
        if not option["attrs"].get("disabled")
        and (option["selected"] or root.pk in json.loads(option["attrs"]["data-object-ancestors"]))
    ]


def dashboard_form(request):
    params = request.GET.copy()
    params.pop("export", None)
    # Quick searches only narrow the visible tree. They never filter the report.
    for key in SEARCH_PARAMS:
        params.pop(key, None)
    for key in LAYOUT_PARAMS:
        if params.get(key) not in RESOURCE_LAYOUTS:
            params.pop(key, None)
    if "objects" in params:
        params.setlist("objects", [value for value in params.getlist("objects") if value])
    # Older saved links can identify a GPR solely by its version.
    version_keys = [key for key in params if key.startswith("version_") or key == "consolidated"]
    if not params.get("mode"):
        params["mode"] = "gpr" if any(params[key] for key in version_keys) else "smg"
    elif params["mode"] == "latest":
        params["mode"] = "gpr"
    if params["mode"] != "gpr":
        for key in version_keys:
            params.pop(key)
    today = timezone.localdate()
    default_start, default_end = today.replace(day=1), today.replace(
        day=monthrange(today.year, today.month)[1]
    )
    if params.get("consolidated", "").isdigit():
        parent = ProjectPlanVersion.objects.filter(
            pk=params["consolidated"], company=request.user.company, status="FIXED"
        ).first()
        if parent:
            default_start, default_end = parent.start_date, parent.end_date
    params.setdefault("start", default_start.isoformat())
    params.setdefault("end", default_end.isoformat())
    params.pop("month", None)
    params.setlist("sections", ["works", "labor", "equipment", "fuel"])
    form = RevenueFilterForm(params, user=request.user)
    if set(request.GET) <= {"layout", "staff", "export"} | SEARCH_PARAMS | LAYOUT_PARAMS:
        defaults = default_dashboard_objects(form.fields["objects"].queryset)
        if defaults:
            params.setlist("objects", defaults)
    form.fields["mode"].choices = [
        ("smg", "СМГ"),
        ("gpr", "ГПР"),
        ("baseline", "Базовый ГПР"),
    ]
    form.configure_filters()
    return params, form


def selected_layout(params):
    value = params.get("layout")
    return value if value in LAYOUTS else "project"


def prepare_objects(data):
    """Use the same visible works and section subtotals on screen and in Excel."""
    cutoff = data["cutoff"]
    days = [cell["date"] for cell in data["daily"]]

    def active_work(row):
        return any(
            cell.get("plan_quantity") or cell.get("plan")
            or (cell["date"] <= cutoff and (cell.get("fact_quantity") or cell.get("fact")))
            for cell in row["daily"]
        ) or any(active_work(child) for child in row.get("components", []))

    def visible_object(obj):
        obj["children"] = [child for child in obj.get("children", []) if visible_object(child)]
        obj["rows"] = [row for row in obj["rows"] if active_work(row)]
        ids = {row["id"] for row in obj["rows"]}
        obj["groups"] = {
            name: visible for name, rows in obj["groups"].items()
            if (visible := [row for row in rows if row["id"] in ids])
        }
        # The previous subtotal owner may have been hidden as a zero row.
        for rows in obj["groups"].values():
            if "section_total" not in rows[0]:
                rows[0]["section_total"] = metrics(combined_daily(rows, days), cutoff)
        return obj["rows"] or obj["children"] or obj["missing_smg"]

    data["objects"] = [obj for obj in data["objects"] if visible_object(obj)]


class RevenueDashboard(View):
    def get(self, request):
        require_roles(request.user, READ_ROLES)
        started = perf_counter()
        logging.getLogger("gpr.report").warning("GPR revenue: preparing filters")
        params, form = dashboard_form(request)
        if request.GET.get("filter_options") == "1":
            return render(request, "analytics/_revenue_work_filters.html", {"form": form, "include_objects": True})
        logging.getLogger("gpr.report").warning("GPR revenue: filters ready %.1fs", perf_counter()-started)
        context = {"form": form, "versions": [form[n] for n in form.version_fields]}
        layout = selected_layout(params)
        context["layout"] = layout
        context["resource_layout"] = params.get("resource_layout", "project")
        context["resource_layouts"] = RESOURCE_LAYOUTS
        context["section_layouts"] = section_layouts(params)
        context["layout_path"] = LAYOUTS[layout][1]
        context["layouts"] = []
        for value, (label, path) in LAYOUTS.items():
            query = params.copy()
            query["layout"] = value
            query.pop("work", None)
            context["layouts"].append({
                "value": value, "label": label, "path": path,
                "url": "?" + query.urlencode() + "#revenue-works",
            })
        if form.is_valid():
            data = build_dashboard(request.user, form.cleaned_data)
            for obj in walk_objects(data["objects"]):
                drill = params.copy()
                drill.setlist("objects", [str(site["object"].pk) for site in walk_objects([obj])])
                drill.pop("work", None)
                obj["url"] = request.path + "?" + drill.urlencode()
                for row in obj["rows"]:
                    query = params.copy()
                    query["work"] = str(row["id"])
                    row["url"] = (
                        request.path
                        + "?"
                        + query.urlencode()
                        + "#work-detail"
                    )
            work_id = params.get("work")
            if work_id:
                row = next((w for w in data["works"] if str(w["id"]) == work_id), None)
                if row is None:
                    raise PermissionDenied(
                        "Работа вне выбранных объектов или фильтров."
                    )
                context["detail"] = work_detail(
                    request.user, row, data["start"], data["cutoff"]
                )
            prepare_objects(data)
            context.update(data)
            chart = {
                "labels": [c["date"].strftime("%d.%m.%Y") for c in data["daily"]],
                "plan": [],
                "fact": [],
                "selections": {},
                "shares": [],
            }
            p = f = 0
            for cell in data["daily"]:
                if cell["plan"] is not None:
                    p += float(cell["plan"])
                if cell["fact"] is not None:
                    f += float(cell["fact"])
                chart["plan"].append(p if cell["plan"] is not None else None)
                chart["fact"].append(
                    f if data["fact"] is not None and cell["date"] <= data["cutoff"] and not data["future"] else None
                )

            def selection(node):
                volume = node["volume"]
                plan_key, fact_key = ("plan_quantity", "fact_quantity") if volume else ("plan", "fact")
                planned = 0
                actual = None
                trend = {"plan": [], "fact": [], "shares": [], "label": node["caption"],
                         "unit": node["unit"] if volume else "₽", "volume": volume}
                for cell in node.pop("daily"):
                    if cell[plan_key] is not None:
                        planned += float(cell[plan_key])
                    if cell[fact_key] is not None:
                        actual = (actual or 0) + float(cell[fact_key])
                    trend["plan"].append(planned if cell[plan_key] is not None else None)
                    trend["fact"].append(actual if cell["date"] <= data["cutoff"] else None)
                chart["selections"][node["key"]] = trend

            def share_entry(key, name):
                trend = chart["selections"][key]
                return {"key": key, "name": name,
                        "plan": next((v for v in reversed(trend["plan"]) if v is not None), None),
                        "fact": next((v for v in reversed(trend["fact"]) if v is not None), 0)}
            days = [cell["date"] for cell in data["daily"]]
            context["tree_rows"] = []
            for node in layout_rows(data["objects"], layout, days, data["cutoff"]):
                selection(node)
                parent = chart["selections"][node["parent"]] if node["parent"] else chart
                if node["volume"] == parent.get("volume", False) and (
                    not node["volume"] or node["unit"] == parent["unit"]
                ):
                    parent["shares"].append(share_entry(node["key"], node["name"]))
                context["tree_rows"].append(node)
            for node in context["tree_rows"]:
                trend = chart["selections"][node["key"]]
                if not trend["shares"]:
                    trend["shares"].append(share_entry(node["key"], node["name"]))
            if context.get("detail"):
                trend = context["detail"]["days"]
                chart["detail"] = {
                    "labels": [d["date"].strftime("%d.%m.%Y") for d in trend],
                    "plan": [float(d["cumulative_plan"]) if d["cumulative_plan"] is not None else None for d in trend],
                    "fact": [float(d["cumulative_fact"]) for d in trend],
                }
            logging.getLogger("gpr.report").warning("GPR revenue: charts ready %.1fs; selections=%s", perf_counter()-started, len(chart["selections"]))
            context["chart"] = chart
            export = params.copy()
            export.pop("work", None)
            export_path = reverse("dashboard:revenue_export") + "?"
            context["export_url"] = export_path + export.urlencode()
            export["export"] = "resources"
            context["resource_export_url"] = export_path + export.urlencode()
            for section in data["resource_sections"]:
                kind = section["kind"]
                section["title"], section["search_label"], section["search_scope"] = RESOURCE_KINDS[kind]
                section["layout"] = context["section_layouts"][kind]
                section["path"], section["reset"], section["shares"] = RESOURCE_LAYOUTS[section["layout"]][1:]
                export["export"] = kind
                section["export_url"] = export_path + export.urlencode()
        # Never expose source snapshots/daily calculation graphs to Django's
        # template resolver: missing optional keys can stringify their entire repr.
        def display_row(row):
            return {key: value for key, value in row.items() if key not in {"sources", "daily", "children", "components"}}
        def display_object(obj):
            return {
                **{k: v for k, v in obj.items() if k not in {"daily", "rows", "groups", "children"}},
                "rows": [display_row(row) for row in obj["rows"]],
                "groups": {name: [display_row(row) for row in rows] for name, rows in obj["groups"].items()},
                "children": [display_object(child) for child in obj["children"]],
            }
        context["objects"] = [display_object(obj) for obj in context.get("objects", [])]
        context["object_rows"] = list(walk_objects(context["objects"]))
        for key in ("works", "daily", "resource_objects"):
            context.pop(key, None)
        logging.getLogger("gpr.report").warning("GPR revenue: rendering page %.1fs", perf_counter()-started)
        response = render(request, "analytics/revenue.html", context)
        logging.getLogger("gpr.report").warning("GPR revenue: response ready %.1fs; bytes=%s", perf_counter()-started, len(response.content))
        return response


class RevenueExport(View):
    @staticmethod
    def write_revenue(sheet, data, layout):
        from openpyxl.styles import Alignment, Font

        prepare_objects(data)
        sheet.title = "Выручка"
        sheet.append(
            [
                "Период",
                str(data["start"]),
                str(data["end"]),
                "Дата среза",
                str(data["cutoff"]),
                LAYOUTS[layout][0],
            ]
        )
        sheet.append(
            [
                "Проект",
                "Строка отчёта",
                "План периода, ₽",
                "План на дату, ₽",
                "Факт на дату, ₽",
                "Выполнение на дату, %",
                "Выполнение периода, %",
                "Отклонение на дату, ₽",
                "Раздел", "Единица", "Объём: план периода", "Объём: план на дату", "Объём: факт на дату", "Объём: отклонение на дату",
                "Источник плана", "Комплексный объект", "Комплексная работа", "Уровень", "Примечание",
            ]
        )
        days = [cell["date"] for cell in data["daily"]]
        path = []
        money_fields = ("plan", "plan_to_date", "fact", "percent_date", "percent_full", "delta")
        for node in layout_rows(data["objects"], layout, days, data["cutoff"]):
            depth = node["depth"]
            path = path[:depth] + [node]
            names = {part["level"]: part["name"] for part in path}
            source = next((part["plan_label"] for part in reversed(path) if part["level"] == "project"), "")
            sheet.append([
                names.get("project"), node["name"], *(node[key] for key in money_fields),
                names.get("section"), node["unit"], node.get("volume_plan"), node.get("volume_plan_to_date"),
                node.get("volume_fact"), node.get("volume_deviation"), source,
                names.get("facility"), names.get("package"), node["level_label"],
                "Часть стоимости не распределена" if node["partial_amount"] else None,
            ])
            index = sheet.max_row
            sheet.row_dimensions[index].outlineLevel = min(7, depth)
            title = sheet.cell(index, 2)
            title.alignment = Alignment(indent=min(7, depth), wrap_text=True)
            title.font = Font(bold=node["has_children"])
        sheet.append([None, "Итого", *(data[key] for key in money_fields)])
        for cell in sheet[sheet.max_row]:
            cell.font = Font(bold=True)
        for column in "CDEFGHKLMN":
            sheet.column_dimensions[column].width = 23
        for column in "IPQRS":
            sheet.column_dimensions[column].width = 32
        sheet.column_dimensions["O"].width = 45
        sheet.sheet_properties.outlinePr.summaryBelow = False

    @staticmethod
    def write_resources(resources, data, layout, plan, kind=None):
        resources.title = RESOURCE_KINDS[kind][0] if kind else "Ресурсы"
        sections = [s for s in data["resource_sections"] if not kind or s["kind"] == kind]
        resources.append(["Дата среза", str(data["resource_cutoff"]), "План", plan])
        if layout == "resource":
            resources.append(["Вид ресурса", "Ресурс", "Группа", "Проект", "План", "Факт", "Отклонение", "Единица"])
            for column in "CD":
                resources.column_dimensions[column].width = 40
            for column in "EFG":
                resources.column_dimensions[column].width = 16
            for section in sections:
                for position in section["positions"]:
                    for site in position["sites"]:
                        total = site["total"]
                        resources.append([
                            section["label"], position["label"], position["group"], site["label"],
                            total["plan"], total["fact"], total["delta"], position["unit"],
                        ])
        elif layout == "group":
            resources.append(["Вид ресурса", "Группа", "Ресурс", "План", "Факт", "Отклонение", "Единица"])
            resources.column_dimensions["C"].width = 40
            for column in "DEF":
                resources.column_dimensions[column].width = 16

            def append_groups(label, groups, path=()):
                # Export one row per resource. Group totals would double-count the same quantities.
                for group in groups:
                    names = (*path, group["label"])
                    append_groups(label, group["children"], names)
                    for row in group["rows"]:
                        total = row["total"]
                        resources.append([
                            label, " → ".join(names), row["label"],
                            total["plan"], total["fact"], total["delta"], row["unit"],
                        ])

            for section in sections:
                append_groups(section["label"], section["groups"])
        else:
            resources.append(["Объект", "Ресурс", "План", "Факт", "Отклонение", "Единица"])
            for obj in data["resource_objects"]:
                for row in obj["rows"]:
                    if kind and row["kind"] != kind:
                        continue
                    resources.append(
                        [
                            obj["name"],
                            row["label"],
                            row["cell"]["plan"],
                            row["cell"]["fact"],
                            row["cell"]["delta"],
                            row["unit"],
                        ]
                    )
        if kind and kind != "labor":
            return
        # Both headcount options are available for comparison in the workbook.
        first = max(8, resources.max_column + 1)
        resources.cell(1, first, "Выработка, ₽/чел.-день")
        resources.cell(1, first + 1, str(data["start"]))
        resources.cell(1, first + 2, str(data["resource_cutoff"]) if data["resource_cutoff"] >= data["start"] else "—")
        for column, heading in enumerate([
            "Персонал", "План, чел.-дн.", "Факт, чел.-дн.", "Выработка по плану",
            "Выработка по факту", "Выполнение, %", "Отклонение",
        ], start=first):
            cell = resources.cell(2, column, heading)
            resources.column_dimensions[cell.column_letter].width = 36 if column == first else 23
        for index, (key, label) in enumerate([
            ("all", "Весь персонал"), ("direct", "Без ИТР и вспомогательного персонала"),
        ], start=3):
            resources.cell(index, first, label)
            for column, field in enumerate(["plan_days", "fact_days", "plan", "fact", "percent", "delta"], start=first + 1):
                cell = resources.cell(index, column, data["productivity"][key][field])
                cell.number_format = "#,##0.00"

    def get(self, request):
        require_roles(request.user, READ_ROLES)
        params, form = dashboard_form(request)
        if not form.is_valid():
            return HttpResponse("Неверные фильтры", status=400)
        from openpyxl import Workbook
        from io import BytesIO

        data = build_dashboard(request.user, form.cleaned_data)
        export = request.GET.get("export")
        resources_only = export == "resources" or export in RESOURCE_KINDS
        workbook = Workbook()
        if not resources_only:
            self.write_revenue(workbook.active, data, selected_layout(params))
        plan = dict(form.fields["mode"].choices)[form.cleaned_data["mode"]]
        layouts = section_layouts(params)
        kinds = [section["kind"] for section in data["resource_sections"]]
        if export in RESOURCE_KINDS:
            sheets = [(export, layouts[export])]
        elif len({layouts[kind] for kind in kinds}) > 1:
            # Different trees have different columns. Keep one header per sheet.
            sheets = [(kind, layouts[kind]) for kind in kinds]
        else:
            layout = layouts[kinds[0]] if kinds else params.get("resource_layout", "project")
            sheets = [(None, layout)]
        for index, (kind, layout) in enumerate(sheets):
            sheet = workbook.active if resources_only and index == 0 else workbook.create_sheet()
            self.write_resources(sheet, data, layout, plan, kind)

        # Spreadsheet text remains literal even when user names begin with '='.
        for sheet in workbook:
            sheet.freeze_panes = "C3"
            for row in sheet:
                for cell in row:
                    if isinstance(cell.value, str):
                        cell.data_type = "s"
            for col in ["A", "B"]:
                sheet.column_dimensions[col].width = 40
        stream = BytesIO()
        workbook.save(stream)
        response = HttpResponse(
            stream.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        filename = f"{export}.xlsx" if resources_only else "revenue.xlsx"
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response
