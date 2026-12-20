from io import BytesIO
from unittest.mock import patch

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
