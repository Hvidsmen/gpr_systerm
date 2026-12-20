from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.planning import test_workspace as fixtures
from apps.planning.models import DailySchedule, DailyScheduleEntry
from apps.production.models import EquipmentFact, FuelFact, LaborFact
from apps.projects.models import ConstructionObject
from apps.resources.models import BrigadeGroup


class RevenueResourceExportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.obj.name = "КТП"
        cls.obj.save(update_fields=["name"])
        cls.child = ConstructionObject.objects.create(
            company=cls.company, project=cls.obj.project, parent=cls.obj, code="child", name="КТП-1",
        )
        cls.planner.assigned_objects.add(cls.child)
        cls.brigade.group = BrigadeGroup.objects.create(company=cls.company, name="Строители")
        cls.brigade.name = "Монтажник"
        cls.brigade.save(update_fields=["group", "name"])
        for site, plan, fact in [(cls.obj, 3, 2), (cls.child, 5, 4)]:
            schedule = DailySchedule.objects.create(
                company=cls.company, construction_object=site, month=fixtures.JAN,
                revision=1, status="APPLIED", created_by=cls.planner,
            )
            DailyScheduleEntry.objects.create(
                schedule=schedule, key=f"labor:{cls.brigade.pk}", kind="labor", label=cls.brigade.name,
                rows=[{"date": fixtures.JAN.isoformat(), "brigade_id": cls.brigade.pk, "planned_workers": plan}],
            )
            LaborFact.objects.create(
                company=cls.company, construction_object=site, date=fixtures.JAN,
                brigade=cls.brigade, actual_workers=fact,
            )

    def export(self, **params):
        self.client.force_login(self.planner)
        with patch("apps.analytics.revenue.timezone.localdate", return_value=fixtures.FEB):
            response = self.client.get(
                reverse("dashboard:revenue_export"),
                {"start": fixtures.JAN.isoformat(), "end": fixtures.JAN.isoformat(), **params},
            )
        self.assertEqual(response.status_code, 200)
        return load_workbook(BytesIO(response.content))

    def test_group_export_lists_each_position_once_and_preserves_other_tables(self):
        default = self.export()
        grouped = self.export(resource_layout="group")
        original, sheet = default["Ресурсы"], grouped["Ресурсы"]
        self.assertEqual(original["A2"].value, "Объект")
        self.assertCountEqual(
            original.iter_rows(min_row=3, max_col=6, values_only=True),
            [("КТП", "Монтажник", 3, 2, -1, "чел."), ("КТП-1", "Монтажник", 5, 4, -1, "чел.")],
        )
        self.assertEqual(
            list(sheet.iter_rows(min_row=2, max_row=2, max_col=7, values_only=True))[0],
            ("Вид ресурса", "Группа", "Ресурс", "План", "Факт", "Отклонение", "Единица"),
        )
        rows = sheet.iter_rows(min_row=3, max_col=7, values_only=True)
        self.assertEqual([row for row in rows if any(row)], [
            ("Должность", "Строители", "Монтажник", 8, 6, -2, "чел."),
        ])
        self.assertEqual(list(grouped["Выручка"].values), list(default["Выручка"].values))
        self.assertEqual(
            list(sheet.iter_rows(min_col=8, values_only=True)),
            list(original.iter_rows(min_col=8, values_only=True)),
        )

    def test_gpr_group_export_keeps_fuel_type_and_only_includes_closing_balance(self):
        for site, balance in [(self.obj, 25), (self.child, 60)]:
            FuelFact.objects.create(
                company=self.company, construction_object=site, date=fixtures.JAN,
                fuel_type="DIESEL", actual_balance=balance, actual_liters=9,
            )
        sheet = self.export(mode="gpr", resource_layout="group")["Ресурсы"]
        rows = sheet.iter_rows(min_row=3, max_col=7, values_only=True)
        self.assertEqual([row for row in rows if row[0] == "ГСМ: остаток"], [
            ("ГСМ: остаток", "Дизельное топливо", "Остаток", None, 85, None, "л"),
        ])

    def test_by_resource_export_keeps_site_details_separate_from_productivity(self):
        complete = self.export(resource_layout="resource")
        self.assertEqual(complete.sheetnames, ["Выручка", "Ресурсы"])
        sheet = complete["Ресурсы"]
        rows = list(sheet.iter_rows(min_row=2, max_col=8, values_only=True))
        self.assertEqual(rows[0], (
            "Вид ресурса", "Ресурс", "Группа", "Проект", "План", "Факт", "Отклонение", "Единица",
        ))
        self.assertCountEqual(rows[1:], [
            ("Должность", "Монтажник", "Строители", "КТП", 3, 2, -1, "чел."),
            ("Должность", "Монтажник", "Строители", "КТП-1", 5, 4, -1, "чел."),
        ])
        self.assertEqual(
            list(sheet.iter_rows(min_col=9, values_only=True)),
            list(self.export()["Ресурсы"].iter_rows(min_col=8, values_only=True)),
        )

    def test_separate_resource_link_keeps_dashboard_filters_and_uses_same_sheet(self):
        self.client.force_login(self.planner)
        params = dict(start=fixtures.JAN.isoformat(), end=fixtures.JAN.isoformat(),
                      objects=self.child.pk, layout="work", staff="direct")
        with patch("apps.analytics.revenue.timezone.localdate", return_value=fixtures.FEB):
            for value in ("project", "resource", "group", "invalid"):
                with self.subTest(layout=value):
                    page = self.client.get(reverse("dashboard:revenue"), {**params, "resource_layout": value})
                    layout = value if value != "invalid" else "project"
                    self.assertEqual(page.context["resource_layout"], layout)
                    self.assertContains(page, 'data-resource-expand', count=1)
                    self.assertContains(page, 'data-resource-collapse', count=1)
                    self.assertContains(page, 'data-resource-export', count=1)
                    self.assertContains(page, f'data-resource-view="{layout}">')
                    self.assertContains(page, f'name="resource_layout" value="{layout}"')
                    self.assertContains(page, 'data-resource-layout="resource" title="Ресурс → Проект"')
                    full = page.context["export_url"]
                    resources = page.context["resource_export_url"]
                    filters = parse_qs(urlsplit(full).query)
                    self.assertNotIn("export", filters)
                    self.assertEqual(filters["objects"], [str(self.child.pk)])
                    self.assertEqual(filters.get("resource_layout", ["project"]), [layout])
                    self.assertEqual(parse_qs(urlsplit(resources).query), {**filters, "export": ["resources"]})
                    response = self.client.get(resources)
                    self.assertEqual(response.status_code, 200)
                    self.assertIn('filename="resources.xlsx"', response["Content-Disposition"])
                    book = load_workbook(BytesIO(response.content))
                    self.assertEqual(book.sheetnames, ["Ресурсы"])
                    complete = load_workbook(BytesIO(self.client.get(full).content))
                    self.assertEqual(list(book.active.values), list(complete["Ресурсы"].values))
                    self.assertEqual(book.active.freeze_panes, "C3")

    def test_direct_resource_download_uses_the_same_default_branch_as_dashboard(self):
        extra = ConstructionObject.objects.create(
            company=self.company, project=self.obj.project, code="elsewhere", name="Другой объект",
        )
        self.planner.assigned_objects.add(extra)
        LaborFact.objects.create(
            company=self.company, construction_object=extra, date=fixtures.JAN,
            brigade=self.brigade, actual_workers=15,
        )
        self.client.force_login(self.planner)
        with patch("apps.analytics.revenue.timezone.localdate", return_value=fixtures.JAN.replace(day=2)):
            response = self.client.get(reverse("dashboard:revenue_export"), {"export": "resources"})
        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(response.content)).active
        self.assertCountEqual([row[0] for row in sheet.iter_rows(min_row=3, values_only=True)], ["КТП", "КТП-1"])

    def add_equipment_and_fuel(self):
        scope = dict(company=self.company, construction_object=self.child, date=fixtures.JAN)
        EquipmentFact.objects.create(**scope, equipment_type=self.equipment, actual_count=7)
        FuelFact.objects.create(**scope, fuel_type="DIESEL", actual_balance=60, actual_liters=9)

    def test_resource_panels_keep_independent_layouts_and_export_only_their_own_rows(self):
        self.add_equipment_and_fuel()
        self.client.force_login(self.planner)
        params = dict(start=fixtures.JAN.isoformat(), end=fixtures.JAN.isoformat(), objects=self.child.pk,
                      labor_layout="group", equipment_layout="resource", fuel_layout="project",
                      find_labor="сварщик", find_equipment="кран", find_fuel="бензин")
        expected = {
            "labor": ("Должности", ["Вид ресурса", "Группа", "Ресурс"], 4),
            "equipment": ("Техника", ["Вид ресурса", "Ресурс", "Группа", "Проект"], 7),
            "fuel": ("ГСМ", ["Объект", "Ресурс"], 60),
        }
        with patch("apps.analytics.revenue.timezone.localdate", return_value=fixtures.FEB):
            page = self.client.get(reverse("dashboard:revenue"), params)
            sections = {s["kind"]: s for s in page.context["resource_sections"]}
            self.assertEqual(set(sections), set(expected))
            for kind, (title, columns, fact) in expected.items():
                with self.subTest(kind=kind):
                    self.assertEqual(sections[kind]["layout"], params[f"{kind}_layout"])
                    url = sections[kind]["export_url"]
                    query = parse_qs(urlsplit(url).query)
                    self.assertEqual(query["export"], [kind])
                    self.assertEqual(query["objects"], [str(self.child.pk)])
                    self.assertFalse(any(key.startswith("find_") for key in query))
                    book = load_workbook(BytesIO(self.client.get(url).content))
                    self.assertEqual(book.sheetnames, [title])
                    sheet = book.active
                    headers = [cell.value for cell in sheet[2]]
                    self.assertEqual(headers[:len(columns)], columns)
                    rows = sheet.iter_rows(min_row=3, values_only=True)
                    self.assertEqual([row[headers.index("Факт")] for row in rows if row[0]], [fact])
                    self.assertEqual("Выработка, ₽/чел.-день" in [cell.value for cell in sheet[1]], kind == "labor")

    def test_combined_resource_export_splits_only_different_layouts_and_honours_legacy_default(self):
        self.add_equipment_and_fuel()
        mixed = self.export(export="resources", resource_layout="group", equipment_layout="resource",
                            fuel_layout="project")
        self.assertEqual(mixed.sheetnames, ["Должности", "Техника", "ГСМ"])
        self.assertEqual([sheet["C2"].value for sheet in mixed], ["Ресурс", "Группа", "План"])
        same = self.export(export="resources", resource_layout="group", equipment_layout="group")
        self.assertEqual(same.sheetnames, ["Ресурсы"])
        self.assertEqual(same.active["B2"].value, "Группа")
