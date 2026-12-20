import json
from io import BytesIO
from unittest.mock import patch
from uuid import UUID

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.accounts.models import UatWaybill
from apps.accounts.uat_sync import fact_number, unclassified_type
from apps.planning import test_workspace as fixtures
from apps.planning.models import DailySchedule, DailyScheduleEntry
from apps.planning.report_services import build_matrix
from apps.production.models import EquipmentFact
from apps.projects.models import ConstructionObject
from apps.resources.models import Equipment
from .revenue import build_dashboard, rows_in


class RevenueUatTests(TestCase):
    day = fixtures.JAN.replace(day=2)
    title = "Техника УАТ без категории"

    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.child = ConstructionObject.objects.create(
            company=cls.company, project=cls.obj.project, parent=cls.obj, name="КТП-1", code="child",
        )
        cls.planner.assigned_objects.add(cls.child)
        cls.unknown = unclassified_type(cls.company)
        cls.codes = []
        # Without a plate, inventory number or VIN the sync uses the waybill
        # identifier. The same machine can get a different key the next day.
        first, second = [
            Equipment.objects.create(company=cls.company, type=cls.unknown, name=name)
            for name in ("Машина 1", "Машина 2")
        ]
        for i, (site, date, machine) in enumerate([
            (cls.obj, fixtures.JAN, first),
            (cls.child, fixtures.JAN, second),
            (cls.obj, cls.day, first),
            (cls.obj, cls.day, second),
        ], start=1):
            identifier = UUID(hex=f"ab12cd34{i:024x}")
            number = fact_number(machine, UatWaybill(source_id=str(identifier) if i == 2 else identifier.hex))
            cls.codes.append(number)
            EquipmentFact.objects.create(
                company=cls.company, construction_object=site, equipment=machine, date=date,
                equipment_type=cls.unknown, equipment_number=number, actual_count=1, comment="[УАТ] Путевые листы",
            )

    def test_daily_totals_and_other_days_survive_rollup_per_object(self):
        for mode in ("smg", "gpr"):
            with self.subTest(mode=mode):
                data = build_dashboard(self.planner, {
                    "start": fixtures.JAN, "end": self.day, "mode": mode,
                }, today=fixtures.FEB)
                section, = data["resource_sections"]
                self.assertEqual(section["total"]["fact"], 2)
                self.assertEqual(json.loads(section["trend"])["fact"], [2, 2])
                row, = rows_in(section["groups"])
                self.assertEqual(row["label"], self.title)
                self.assertEqual(json.loads(row["trend"])["fact"], [2, 2])
                by_object = {}
                for site in data["resource_objects"]:
                    entry, = site["rows"]
                    self.assertEqual(entry["label"], self.title)
                    by_object[site["name"]] = entry["cell"]["fact"]
                self.assertEqual(by_object, {self.obj.name: 2, self.child.name: None})
        self.assertCountEqual(
            EquipmentFact.objects.filter(company=self.company).values_list("equipment_number", flat=True),
            self.codes,
        )

    def test_dashboard_searches_by_both_names_but_detailed_report_retains_identifiers(self):
        filters = {"start": fixtures.JAN, "end": self.day, "mode": "gpr"}
        for query in (self.unknown.name, self.title):
            data = build_dashboard(self.planner, {**filters, "equipment_q": query}, today=fixtures.FEB)
            section, = data["resource_sections"]
            self.assertEqual(json.loads(section["trend"])["fact"], [2, 2])
        report = build_matrix(self.planner, {**filters, "sections": ["equipment"], "daily": True})
        labels = [
            row["label"] for site in report["objects"]
            for section in site["sections"] for row in rows_in(section["groups"])
        ]
        self.assertCountEqual(labels, [f"{self.unknown.name} {number}" for number in self.codes])

    def test_known_types_match_the_unnumbered_plan_and_keep_real_numbers(self):
        schedule = DailySchedule.objects.create(
            company=self.company, construction_object=self.obj, month=fixtures.JAN,
            revision=1, status="APPLIED", created_by=self.planner,
        )
        DailyScheduleEntry.objects.create(
            schedule=schedule, key=f"equipment:{self.equipment.pk}", kind="equipment", label=self.equipment.name,
            rows=[{"date": self.day.isoformat(), "equipment_type_id": self.equipment.pk,
                   "equipment_number": "", "planned_count": 3}],
        )
        fallback = "UAT-" + "AB12" * 8
        real_numbers = ("А002ММ89", "ИНВ-42", "UAT-123")
        for number in (fallback, *real_numbers):
            EquipmentFact.objects.create(
                company=self.company, construction_object=self.obj, date=self.day, equipment_type=self.equipment,
                equipment_number=number, actual_count=1, comment="[УАТ] Путевые листы" if number == fallback else "",
            )
        data = build_dashboard(self.planner, {
            "start": self.day, "end": self.day, "mode": "smg", "equipment_q": self.equipment.name,
        }, today=fixtures.FEB)
        section, = data["resource_sections"]
        rows = rows_in(section["groups"])
        self.assertCountEqual([row["label"] for row in rows], [
            self.equipment.name, *(f"{self.equipment.name} {number}" for number in real_numbers),
        ])
        self.assertTrue(all(row["total"]["fact"] == 1 for row in rows))
        main = next(row for row in rows if row["label"] == self.equipment.name)
        self.assertEqual(main["total"]["plan"], 3)
        self.assertEqual(section["total"]["plan"], 3)
        self.assertEqual(section["total"]["fact"], 4)

    def test_excel_and_dashboard_do_not_expose_waybill_codes(self):
        self.client.force_login(self.planner)
        filters = {"start": str(fixtures.JAN), "end": str(self.day), "mode": "smg"}
        with patch("apps.analytics.revenue.timezone.localdate", return_value=fixtures.FEB):
            page = self.client.get(reverse("dashboard:revenue"), filters)
            self.assertContains(page, self.title)
            for code in self.codes:
                self.assertNotContains(page, code)
            for layout in ("project", "group", "resource"):
                with self.subTest(layout=layout):
                    response = self.client.get(reverse("dashboard:revenue_export"), {
                        **filters, "resource_layout": layout,
                    })
                    self.assertEqual(response.status_code, 200)
                    sheet = load_workbook(BytesIO(response.content))["Ресурсы"]
                    header = [cell.value for cell in sheet[2]]
                    values = list(sheet.iter_rows(min_row=3, values_only=True))
                    for code in self.codes:
                        self.assertNotIn(code, str(values))
                    facts = [row[header.index("Факт")] for row in values if row[header.index("Ресурс")] == self.title]
                    self.assertCountEqual(facts, [2] if layout == "group" else [2, None])
