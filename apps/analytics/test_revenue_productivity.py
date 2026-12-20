from datetime import date
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.planning import test_workspace as fixtures
from apps.planning.models import DailySchedule, DailyScheduleEntry
from apps.production.models import DailyFact, LaborFact
from apps.resources.models import Brigade, BrigadeGroup, BrigadeMacroGroup
from apps.works.progress import work_specification

from .revenue import build_dashboard


class RevenueProductivityTests(TestCase):
    days = [date(2026, 1, n) for n in (1, 2, 3)]

    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.schedule = DailySchedule.objects.create(
            company=cls.company, construction_object=cls.obj, month=fixtures.JAN,
            revision=1, status="APPLIED", created_by=cls.planner,
        )
        # The simple work costs 10 ₽ per unit. Work facts cover the first two days.
        DailyScheduleEntry.objects.create(
            schedule=cls.schedule, key=f"work:{cls.simple.pk}", kind="work",
            label=cls.simple.name, metadata=work_specification(cls.simple),
            rows=[
                {"date": day.isoformat(), "quantity": str(qty), "item_id": None}
                for day, qty in zip(cls.days, (12, 48, 92))
            ],
        )
        for day, qty in zip(cls.days[:2], (10, 30)):
            DailyFact.objects.create(
                company=cls.company, project_work=cls.simple, date=day, actual_quantity=qty,
            )

    def workers(self, brigade, plan, fact):
        DailyScheduleEntry.objects.create(
            schedule=self.schedule, key=f"labor:{brigade.pk}", kind="labor", label=brigade.name,
            rows=[
                {"date": day.isoformat(), "brigade_id": brigade.pk, "planned_workers": count}
                for day, count in zip(self.days, plan)
            ],
        )
        for day, count in zip(self.days, fact):
            LaborFact.objects.create(
                company=self.company, construction_object=self.obj,
                brigade=brigade, date=day, actual_workers=count,
            )

    def productivity(self, today=None, start=fixtures.JAN):
        filters = {"start": start, "end": self.days[-1], "mode": "smg"}
        return build_dashboard(self.planner, filters, today=today or self.days[-1])["productivity"]

    def add_mixed_staff(self):
        self.workers(self.brigade, (1, 5, 9), (2, 2, 6))
        for index, name in enumerate((
            "ИТР Состав", "Основной ИТР", "Вспомогательный ИТР", "Вспомогательный персонал",
        )):
            if index % 2:
                category = {"macro_group": BrigadeMacroGroup.objects.create(company=self.company, name=name)}
            else:
                category = {"group": BrigadeGroup.objects.create(company=self.company, name=name)}
            brigade = Brigade.objects.create(
                company=self.company, code=f"support-{index}", name=f"Должность {index}", **category,
            )
            self.workers(brigade, (1, index % 2, 1), (index % 2, 1, 1))

    def test_common_cutoff_and_person_days_with_and_without_support_staff(self):
        self.add_mixed_staff()
        # Both numerator and denominator stop on Jan 2, the resource cutoff.
        # Revenue = 600 ₽ planned and 400 ₽ actual. Use the ratio of sums.
        result = self.productivity()
        all_staff, direct = result["all"], result["direct"]
        self.assertEqual((all_staff["plan_days"], all_staff["fact_days"]), (12, 10))
        self.assertEqual((all_staff["plan"], all_staff["fact"]), (50, 40))
        self.assertEqual((all_staff["percent"], all_staff["delta"]), (80, -10))
        self.assertEqual((direct["plan_days"], direct["fact_days"]), (6, 4))
        self.assertEqual((direct["plan"], direct["fact"]), (100, 100))
        self.assertEqual((direct["percent"], direct["delta"]), (100, 0))

    def test_excel_includes_both_staff_options_and_the_comparison_dates(self):
        self.add_mixed_staff()
        self.client.force_login(self.planner)
        with patch("apps.analytics.revenue.timezone.localdate", return_value=self.days[-1]):
            response = self.client.get(
                reverse("dashboard:revenue_export"),
                {"start": "2026-01-01", "end": "2026-01-03", "staff": "direct"},
            )
        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(response.content))["Ресурсы"]
        self.assertEqual((sheet["I1"].value, sheet["J1"].value), ("2026-01-01", "2026-01-02"))
        self.assertEqual(sheet["K2"].value, "Выработка по плану")
        rows = list(sheet.iter_rows(min_row=3, max_row=4, min_col=8, max_col=14, values_only=True))
        self.assertEqual(rows[0], ("Весь персонал", 12, 10, 50, 40, 80, -10))
        self.assertEqual(rows[1], ("Без ИТР и вспомогательного персонала", 6, 4, 100, 100, 100, 0))

    def test_today_with_work_fact_uses_today_for_revenue_resources_and_rates(self):
        DailyFact.objects.create(
            company=self.company, project_work=self.simple, date=self.days[-1], actual_quantity=40,
        )
        self.workers(self.brigade, (1, 5, 9), (2, 2, 6))
        report = build_dashboard(
            self.planner, {"start": self.days[0], "end": self.days[-1], "mode": "smg"},
            today=self.days[-1],
        )
        self.assertEqual(report["cutoff"], self.days[-1])
        self.assertEqual(report["resource_cutoff"], self.days[-1])
        self.assertEqual(report["resources"]["labor"]["fact"], 6)
        rate = report["productivity"]["all"]
        self.assertEqual((rate["plan_days"], rate["fact_days"]), (15, 10))
        self.assertEqual((rate["plan_revenue"], rate["fact_revenue"]), (1520, 800))
        self.assertEqual(rate["fact"], 80)

    def test_closed_period_uses_the_selected_days_including_the_last_day(self):
        DailyFact.objects.create(
            company=self.company, project_work=self.simple, date=self.days[-1], actual_quantity=40,
        )
        self.workers(self.brigade, (1, 5, 9), (2, 2, 6))
        result = self.productivity(today=fixtures.FEB, start=self.days[1])["direct"]
        self.assertEqual((result["plan_days"], result["fact_days"]), (14, 8))
        self.assertEqual(result["plan"], 100)
        self.assertEqual(result["fact"], Decimal("87.5"))

    def test_zero_workers_do_not_produce_a_zero_rate_or_a_percentage(self):
        self.workers(self.brigade, (0, 0, 9), (0, 0, 6))
        result = self.productivity()
        for mode in ("all", "direct"):
            for key in ("plan", "fact", "percent", "delta"):
                self.assertIsNone(result[mode][key])

    def test_zero_output_with_recorded_workers_is_a_real_zero(self):
        self.workers(self.brigade, (1, 5, 9), (2, 2, 6))
        DailyFact.objects.filter(project_work=self.simple).update(actual_quantity=0)
        result = self.productivity()["all"]
        self.assertEqual(result["fact"], 0)
        self.assertEqual(result["percent"], 0)
        self.assertEqual(result["delta"], -100)

    def test_fact_is_available_without_an_applied_smg(self):
        self.workers(self.brigade, (1, 5, 9), (2, 2, 6))
        DailySchedule.objects.filter(pk=self.schedule.pk).update(status="DRAFT")
        result = self.productivity()["all"]
        self.assertIsNone(result["plan"])
        self.assertEqual(result["fact_days"], 4)
        self.assertEqual(result["fact"], 100)
        self.assertIsNone(result["percent"])
        self.assertIsNone(result["delta"])
