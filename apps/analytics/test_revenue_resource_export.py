from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.planning import test_workspace as fixtures
from apps.planning.models import DailySchedule, DailyScheduleEntry
from apps.production.models import FuelFact, LaborFact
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
