from datetime import date
from io import BytesIO
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.planning import test_workspace as fixtures
from apps.planning.daily_schedule import create as create_schedule
from apps.planning.models import DailySchedule, ResourceMonthAllocation
from apps.production.models import DailyFact, LaborFact


class RevenuePlanChoiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        workspace = fixtures.WorkspaceTests.create(cls, [cls.simple])
        ResourceMonthAllocation.objects.create(
            company=cls.company, version=workspace.baseline_version, kind="labor",
            month=fixtures.FEB, brigade=cls.brigade, count=10,
        )
        cls.baseline = fixtures.WorkspaceTests.approve(cls, workspace.baseline_version)
        forecast = fixtures.WorkspaceTests.choose(cls, workspace, qty=220)
        cls.forecast = fixtures.WorkspaceTests.approve(cls, forecast)
        schedule = create_schedule(cls.planner, cls.forecast, fixtures.FEB)
        entry = schedule.entries.get(kind="work")
        # February quantities at 10 ₽ per unit: baseline 200, forecast 220, СМГ 170.
        entry.rows = [dict(entry.rows[0], quantity="170")]
        entry.save(update_fields=["rows"])
        DailySchedule.objects.filter(pk=schedule.pk).update(status="APPLIED")
        cls.version_field = f"version_{cls.obj.pk}"

    def setUp(self):
        self.client.force_login(self.planner)

    def dashboard(self, **filters):
        with patch("apps.analytics.revenue.timezone.localdate", return_value=fixtures.MAR):
            response = self.client.get(
                reverse("dashboard:revenue"),
                {"start": "2026-02-01", "end": "2026-02-28", **filters},
            )
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertTrue(form.is_valid(), form.errors)
        return response

    def test_default_selects_applied_smg(self):
        context = self.dashboard().context
        self.assertEqual(context["form"]["mode"].value(), "smg")
        self.assertEqual(context["plan"], 1700)
        self.assertIsNotNone(context["resources"]["labor"]["plan"])

    def test_gpr_uses_latest_approved_version_without_smg_overlay(self):
        context = self.dashboard(mode="gpr").context
        self.assertEqual(context["plan"], 2200)

    def test_gpr_allows_earlier_approved_version_for_object(self):
        context = self.dashboard(mode="gpr", **{self.version_field: self.baseline.pk}).context
        self.assertEqual(context["plan"], 2000)

    def test_smg_ignores_previous_gpr_version_selection(self):
        context = self.dashboard(mode="smg", consolidated="9999", **{self.version_field: self.baseline.pk}).context
        self.assertEqual(context["plan"], 1700)
        self.assertNotIn("consolidated", context["export_url"])
        self.assertNotIn(self.version_field, context["export_url"])

    def test_missing_smg_keeps_facts_without_substituting_approved_gpr(self):
        DailySchedule.objects.filter(construction_object=self.obj, month=fixtures.FEB).update(status="DRAFT")
        DailyFact.objects.create(
            company=self.company, project_work=self.simple, date=fixtures.FEB, actual_quantity=4
        )
        LaborFact.objects.create(
            company=self.company, construction_object=self.obj, brigade=self.brigade,
            date=date(2026, 2, 28), actual_workers=7,
        )
        response = self.dashboard(work=self.simple.pk)
        self.assertEqual(self.dashboard(mode="baseline").context["resources"]["labor"]["plan"], 10)
        self.assertIsNone(response.context["resources"]["labor"]["plan"])
        self.assertEqual(response.context["resources"]["labor"]["fact"], 7)
        self.assertIsNone(response.context["delta"])
        self.assertIsNone(response.context["detail"]["target"])
        self.assertEqual(response.context["chart"]["detail"]["plan"], [None])
        self.assertIsNone(response.context["plan"])
        self.assertEqual(response.context["fact"], 40)
        self.assertContains(response, "Нет СМГ")

    def test_work_detail_uses_applied_smg_quantities(self):
        DailySchedule.objects.filter(construction_object=self.obj, month=fixtures.FEB).update(source=None)
        detail = self.dashboard(mode="smg", work=self.simple.pk).context["detail"]
        self.assertFalse(detail["no_plan"])
        self.assertEqual(detail["target"], 170)
        self.assertEqual(detail["days"][-1]["cumulative_plan"], 170)

    def test_explicit_version_in_legacy_link_and_switch_to_baseline(self):
        chosen = self.dashboard(**{self.version_field: self.forecast.pk})
        self.assertEqual(chosen.context["plan"], 2200)
        baseline = self.dashboard(mode="baseline", **{self.version_field: self.forecast.pk})
        self.assertEqual(baseline.context["plan"], 2000)
        self.assertNotIn(self.version_field, baseline.context["export_url"])

    def test_two_smg_months_and_uncovered_month_in_detail(self):
        schedule = create_schedule(self.planner, self.baseline, fixtures.JAN)
        DailySchedule.objects.filter(pk=schedule.pk).update(status="APPLIED")
        DailyFact.objects.create(
            company=self.company, project_work=self.simple, date=fixtures.MAR, actual_quantity=5,
        )
        response = self.dashboard(start="2026-01-01", end="2026-03-31", work=self.simple.pk)
        self.assertContains(response, "Нет СМГ за 03.2026")
        self.assertEqual(response.context["plan"], 4700)
        self.assertEqual(response.context["fact"], 50)
        self.assertIsNone(response.context["chart"]["plan"][-1])
        self.assertEqual(response.context["detail"]["target"], 470)
        self.assertIsNone(response.context["detail"]["days"][-1]["cumulative_plan"])

    def test_no_smg_and_no_activity_still_identifies_missing_month(self):
        response = self.dashboard(start="2026-01-01", end="2026-01-31")
        self.assertContains(response, "Нет СМГ за 01.2026")
        self.assertEqual(response.context["objects"][0]["object"], self.obj)
        self.assertIsNone(response.context["plan"])

    def test_export_and_drill_keep_source_and_chosen_version(self):
        for filters, expected, label in [
            ({}, 1700, "СМГ"),
            ({"mode": "gpr", self.version_field: self.baseline.pk}, 2000, "ГПР · v1"),
            ({"start": "2026-01-01", "end": "2026-01-31"}, None, "Нет СМГ за 01.2026"),
        ]:
            with self.subTest(label=label):
                page = self.dashboard(**filters)
                export = self.client.get(page.context["export_url"])
                self.assertEqual(export.status_code, 200)
                sheet = load_workbook(BytesIO(export.content))["Выручка"]
                self.assertEqual(sheet["C3"].value, expected)
                self.assertIn(label, sheet["O3"].value)
                if expected:
                    url = page.context["objects"][0]["rows"][0]["url"]
                    self.assertEqual(self.client.get(url).context["plan"], expected)
