from datetime import date
from io import BytesIO
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.planning import test_workspace as fixtures
from apps.planning.models import DailySchedule, DailyScheduleEntry
from apps.production.models import DailyFact
from apps.works.progress import work_specification


class RevenueCutoffTests(TestCase):
    today = date(2026, 12, 20)

    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        schedule = DailySchedule.objects.create(
            company=cls.company, construction_object=cls.obj, month=cls.today.replace(day=1),
            status="APPLIED", revision=1, created_by=cls.planner,
        )
        # 10 ₽ per unit. The smg covers yesterday, today and tomorrow.
        DailyScheduleEntry.objects.create(
            schedule=schedule, key=f"work:{cls.simple.pk}", kind="work",
            label=cls.simple.name, metadata=work_specification(cls.simple),
            rows=[
                {"date": f"2026-12-{day}", "quantity": str(qty), "item_id": None}
                for day, qty in [(19, 12), (20, 20), (21, 37)]
            ],
        )

    def setUp(self):
        self.client.force_login(self.planner)
        clock = patch("apps.analytics.revenue.timezone.localdate", return_value=self.today)
        clock.start()
        self.addCleanup(clock.stop)

    def dashboard(self, start="2026-12-01", end="2026-12-31", layout="project", **params):
        page = self.client.get(
            reverse("dashboard:revenue"),
            {"mode": "smg", "layout": layout, "start": start, "end": end, **params},
        )
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context["form"].errors)
        return page.context

    def test_plan_to_date_excludes_today_at_every_level_of_each_layout(self):
        for layout in ("project", "work", "section"):
            with self.subTest(layout=layout):
                data = self.dashboard(layout=layout)
                self.assertEqual(data["cutoff"], date(2026, 12, 19))
                self.assertEqual((data["plan"], data["plan_to_date"]), (690, 120))
                rows = data["tree_rows"]
                self.assertTrue(rows)
                for row in rows:
                    self.assertEqual((row["plan"], row["plan_to_date"]), (690, 120), row["name"])
                work = next(row for row in rows if row["level"] == "work")
                self.assertEqual((work["volume_plan"], work["volume_plan_to_date"]), (69, 12))

    def test_excel_uses_the_same_closed_day_for_amounts_and_quantities(self):
        response = self.client.get(self.dashboard()["export_url"])
        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(response.content))["Выручка"]
        self.assertEqual(sheet["E1"].value, "2026-12-19")
        rows = list(sheet.iter_rows(min_row=3, values_only=True))
        self.assertEqual(rows[-1][1], "Итого")
        for row in rows:
            self.assertEqual(row[2:4], (690, 120), row[1])
        work = next(row for row in rows if row[1] == self.simple.name)
        self.assertEqual(work[10:12], (69, 12))

    def test_completed_period_keeps_its_last_day(self):
        data = self.dashboard(end="2026-12-18")
        self.assertEqual(data["cutoff"], date(2026, 12, 18))
        self.assertEqual(data["plan"], data["plan_to_date"])

    def test_period_starting_today_has_full_plan_but_no_plan_to_date(self):
        data = self.dashboard(start="2026-12-20")
        self.assertFalse(data["future"])
        self.assertEqual(data["plan"], 570)
        self.assertIsNone(data["plan_to_date"])
        work = next(row for row in data["tree_rows"] if row["level"] == "work")
        self.assertEqual(work["volume_plan"], 57)
        self.assertIsNone(work["volume_plan_to_date"])

    def test_today_fact_advances_cutoff_in_cards_detail_charts_and_excel(self):
        for day, qty in [(19, 5), (20, 7), (21, 33)]:
            DailyFact.objects.create(
                company=self.company, project_work=self.simple,
                date=self.today.replace(day=day), actual_quantity=qty,
            )
        data = self.dashboard(work=self.simple.pk)
        self.assertEqual(data["cutoff"], self.today)
        self.assertEqual((data["plan"], data["plan_to_date"], data["fact"]), (690, 320, 120))
        self.assertEqual(data["delta"], -200)
        self.assertEqual(data["percent_date"], 37.5)
        self.assertEqual(data["detail"]["target"], 32)
        self.assertEqual(data["detail"]["records_count"], 2)
        self.assertEqual(data["chart"]["fact"][18:21], [50, 120, None])
        self.assertEqual(data["chart"]["plan"][18:21], [120, 320, 690])
        book = load_workbook(BytesIO(self.client.get(data["export_url"]).content))
        self.assertEqual(book["Выручка"]["E1"].value, "2026-12-20")
        self.assertEqual(book["Выручка"]["D3"].value, 320)
        self.assertEqual(book["Выручка"]["E3"].value, 120)
        self.assertEqual(book["Ресурсы"]["B1"].value, "2026-12-20")

    def test_zero_fact_is_a_record_even_in_a_period_starting_today(self):
        DailyFact.objects.create(
            company=self.company, project_work=self.simple, date=self.today, actual_quantity=0,
        )
        data = self.dashboard(start="2026-12-20")
        self.assertEqual(data["cutoff"], self.today)
        self.assertEqual((data["plan_to_date"], data["fact"], data["delta"]), (200, 0, -200))

    def test_today_fact_outside_work_filter_does_not_change_cutoff(self):
        DailyFact.objects.create(
            company=self.company, project_work=self.composite, work_item=self.a,
            date=self.today, actual_quantity=1,
        )
        self.assertEqual(self.dashboard()["cutoff"], self.today)
        filtered = self.dashboard(works_q=self.simple.name)
        self.assertEqual(filtered["cutoff"], date(2026, 12, 19))
        self.assertEqual(filtered["plan_to_date"], 120)
