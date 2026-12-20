from copy import deepcopy
from datetime import date
from decimal import Decimal as D
from io import BytesIO
from unittest.mock import patch
from django.test import TestCase
from django.urls import reverse
from django.core.exceptions import ValidationError
from openpyxl import load_workbook
from apps.planning import test_workspace as fixtures
from apps.planning.workspace_services import WorkspaceService
from apps.planning.models import ResourceMonthAllocation, WorkMonthAllocation
from apps.production.models import DailyFact, LaborFact, EquipmentFact, FuelFact
from apps.works.models import WorkPrice
from apps.works.prices import change_price, price_on
from .revenue import build_dashboard
from .revenue_detail import work_detail

JAN = fixtures.JAN
END = date(2026, 1, 31)


class RevenueTests(TestCase):
    setUpTestData = classmethod(fixtures.WorkspaceTests.setUpTestData.__func__)
    create = fixtures.WorkspaceTests.create
    approve = fixtures.WorkspaceTests.approve

    def data(self, **kwargs):
        return {
            "start": JAN,
            "end": END,
            "mode": "latest",
            "sections": ["works", "labor", "equipment", "fuel"],
            **kwargs,
        }

    def test_unpriced_work_selects_quantity_trend_without_navigation(self):
        from apps.works.models import WorkPrice
        self.simple.unit_price = 0
        self.simple.save()
        WorkPrice.objects.filter(work=self.simple).update(price=0)
        version = self.approve(self.create([self.simple]).baseline_version)
        DailyFact.objects.create(company=self.company, project_work=self.simple, date=JAN, actual_quantity=4)
        self.client.force_login(self.planner)
        response = self.client.get(reverse("dashboard:revenue"), {"mode": "gpr", "start": str(JAN), "end": str(END)})
        self.assertEqual(response.status_code, 200)
        key = f"work-{self.obj.pk}-{self.simple.pk}"
        trend = response.context["chart"]["selections"][key]
        self.assertTrue(trend["volume"])
        self.assertEqual(trend["unit"], "m")
        self.assertEqual(trend["plan"][-1], 300)
        self.assertEqual(trend["fact"][0], 4)
        self.assertContains(response, f'data-revenue-select="{key}"')
        self.assertContains(response, "Разбор")

    def test_period_projection_filters_days_and_reuses_saved_data(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from apps.planning.models import GlobalPlanVersion, ReportSnapshotProjection
        from apps.planning.report_projection import period_snapshot
        if connection.vendor != "sqlite":
            self.skipTest("Native projection uses SQLite JSON functions")
        version = self.approve(self.create([self.simple]).baseline_version)
        version.refresh_from_db()
        original = deepcopy(version.snapshot)
        version = GlobalPlanVersion.objects.defer("snapshot").get(pk=version.pk)
        with CaptureQueriesContext(connection) as queries:
            projected = period_snapshot(version, JAN, date(2026, 1, 3))
        self.assertIn("snapshot", version.get_deferred_fields())
        self.assertNotIn("works", projected.get("monthly_inputs", {}))
        for spec, old in zip(projected["works"], original["works"]):
            self.assertEqual(spec["daily"], [row for row in old["daily"] if str(JAN) <= row["date"] <= "2026-01-03"])
            self.assertEqual(spec.get("items"), old.get("items"))
            self.assertEqual(spec.get("revenue_prices"), old.get("revenue_prices"))
        self.assertEqual(ReportSnapshotProjection.objects.count(), 1)
        with CaptureQueriesContext(connection) as queries:
            again = period_snapshot(version, JAN, date(2026, 1, 3))
        self.assertEqual(again, projected)
        self.assertEqual(len(queries), 1)
        self.assertNotIn(GlobalPlanVersion._meta.db_table, queries[0]["sql"])

    def test_report_version_choices_do_not_load_plan_snapshots(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from apps.planning.report_forms import MatrixReportForm
        from apps.planning.models import GlobalPlanVersion
        self.approve(self.create([self.simple]).baseline_version)
        with CaptureQueriesContext(connection) as queries:
            form = MatrixReportForm(user=self.planner)
            self.assertTrue(form.version_fields)
            for name in form.version_fields:
                list(form.fields[name].choices)
        self.assertFalse(any(GlobalPlanVersion._meta.db_table in q["sql"] and
                             '"snapshot"' in q["sql"] for q in queries))

    def test_home_dashboard_loads_global_snapshots_once(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from apps.planning.models import GlobalPlanVersion
        self.approve(self.create([self.simple]).baseline_version)
        self.client.force_login(self.planner)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("dashboard:index"))
        self.assertEqual(response.status_code, 200)
        snapshot_queries = [q["sql"] for q in queries if
                            GlobalPlanVersion._meta.db_table in q["sql"] and
                            '"snapshot"' in q["sql"]]
        self.assertEqual(len(snapshot_queries), 0)

    def test_dashboard_builds_work_and_resources_in_separate_matrices(self):
        from apps.planning.report_services import build_matrix
        self.approve(self.create([self.simple]).baseline_version)
        with patch("apps.analytics.revenue.build_matrix", wraps=build_matrix) as matrix:
            report = build_dashboard(self.planner, self.data(), today=END)
        self.assertEqual(matrix.call_count, 2)
        self.assertEqual(matrix.call_args_list[0].args[1]["sections"], ["works"])
        self.assertEqual(set(matrix.call_args_list[1].args[1]["sections"]),
                         {"labor", "equipment", "fuel"})
        self.assertTrue(report["works"])

    def test_hidden_subtotal_owner_does_not_expose_snapshot_to_template(self):
        class LargeSnapshotReference:
            def __repr__(self):
                raise AssertionError("Template attempted to stringify the source snapshot")
        self.approve(self.create([self.simple]).baseline_version)
        report = build_dashboard(self.planner, self.data(), today=END)
        obj = report["objects"][0]
        zero = obj["rows"][0]
        visible = deepcopy(zero)
        visible.pop("section_total", None)
        visible["id"] += 100000
        visible["sources"] = [LargeSnapshotReference()]
        zero["sources"] = [LargeSnapshotReference()]
        for cell in zero["daily"]:
            cell.update(plan=D(0), fact=D(0), plan_quantity=D(0), fact_quantity=D(0))
        obj["rows"] = [zero, visible]
        obj["groups"] = {zero["group"]: [zero, visible]}
        report["works"] = [zero, visible]
        self.client.force_login(self.planner)
        with patch("apps.analytics.revenue_views.build_dashboard", return_value=report):
            response = self.client.get(reverse("dashboard:revenue"), {"mode": "gpr", "start": str(JAN), "end": str(END)})
        self.assertEqual(response.status_code, 200)
        rendered = response.context["objects"][0]["rows"][0]
        self.assertNotIn("sources", rendered)
        self.assertNotIn("daily", rendered)
        self.assertEqual(rendered["section_total"]["plan"], visible["plan"])
        with self.assertRaises(KeyError):
            response.context["works"]

    def test_dashboard_hides_zero_rows_but_keeps_unpriced_volume(self):
        self.approve(self.create([self.simple]).baseline_version)
        report = build_dashboard(self.planner, self.data(), today=END)
        row = report["objects"][0]["rows"][0]
        for cell in row["daily"]:
            cell.update(plan=D(0), fact=D(0), plan_quantity=D(0), fact_quantity=D(0))
        self.client.force_login(self.planner)
        with patch("apps.analytics.revenue_views.build_dashboard", return_value=deepcopy(report)):
            response = self.client.get(reverse("dashboard:revenue"), {"mode": "gpr", "start": str(JAN), "end": str(END)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["objects"], [])
        self.assertEqual(response.context["chart"]["shares"], [])
        row["daily"][0]["plan_quantity"] = D(1)
        with patch("apps.analytics.revenue_views.build_dashboard", return_value=report):
            response = self.client.get(reverse("dashboard:revenue"), {"mode": "gpr", "start": str(JAN), "end": str(END)})
        self.assertEqual(len(response.context["objects"][0]["rows"]), 1)

    def test_month_plan_and_cutoff_percentages_and_price_history(self):
        work = self.simple
        workspace = self.create([work])
        self.approve(workspace.baseline_version)
        workspace.baseline_version.refresh_from_db()
        frozen = deepcopy(workspace.baseline_version.snapshot)
        DailyFact.objects.create(
            company=self.company, project_work=work, date=JAN, actual_quantity=4
        )
        original = work.price_history.first()
        change_price(
            self.planner, work.pk, D(20), date.min, "Correct original price", original
        )
        report = build_dashboard(self.planner, self.data(), today=date(2026, 1, 15))
        row = report["works"][0]
        self.assertEqual(
            row["plan"], sum((r["plan_quantity"] or 0 for r in row["daily"]), D(0)) * 10
        )
        self.assertEqual(report["fact"], D(80))
        section_total = row["section_total"]
        self.assertEqual(section_total["plan"], row["plan"])
        self.assertEqual(section_total["fact"], D(80))
        self.assertEqual(section_total["delta"], section_total["fact"] - section_total["plan_to_date"])
        self.assertEqual(row["volume_plan"], D(300))
        self.assertEqual(row["volume_fact"], D(4))
        self.assertEqual(row["volume_deviation"], row["volume_fact"] - row["volume_plan_to_date"])
        self.assertEqual(row["volume_plan_to_date"], sum((cell["plan_quantity"] or 0 for cell in row["daily"] if cell["date"] <= date(2026, 1, 14)), D(0)))
        self.assertEqual(row["group"], work.section.name)
        self.assertEqual(list(report["objects"][0]["groups"]), [work.section.name])
        self.assertEqual(report["percent_date"], D(80) / report["plan_to_date"] * 100)
        self.assertEqual(report["percent_full"], D(80) / report["plan"] * 100)
        self.assertEqual(
            report["delta"], report["volume_delta"] + report["price_delta"]
        )
        workspace.baseline_version.refresh_from_db()
        self.assertEqual(workspace.baseline_version.snapshot, frozen)
        self.assertEqual(work.price_history.count(), 2)

    def test_gpr_plan_to_date_excludes_today_without_fact_but_keeps_full_period(self):
        self.approve(self.create([self.simple]).baseline_version)
        report = build_dashboard(self.planner, self.data(), today=JAN.replace(day=6))
        work = report["works"][0]
        self.assertGreater(work["daily"][5]["plan"], 0)
        through_yesterday = sum(day["plan"] or 0 for day in work["daily"][:5])
        self.assertGreater(through_yesterday, 0)
        self.assertEqual(report["plan_to_date"], through_yesterday)
        self.assertEqual(work["plan_to_date"], through_yesterday)
        self.assertEqual(report["plan"], sum(day["plan"] or 0 for day in work["daily"]))

    def test_composite_is_counted_once_and_uses_prior_history(self):
        workspace = self.create([self.composite])
        self.approve(workspace.baseline_version)
        for item, day, qty in [
            (self.a, date(2025, 12, 31), 10),
            (self.b, date(2025, 12, 31), 12),
            (self.b, JAN, 3),
        ]:
            DailyFact.objects.create(
                company=self.company,
                project_work=self.composite,
                work_item=item,
                date=day,
                actual_quantity=qty,
            )
        report = build_dashboard(self.planner, self.data(), today=JAN)
        self.assertEqual(
            report["fact"], D(100)
        )  # 4 -> 5 units, not sum of item revenue.
        self.assertEqual(len(report["works"]), 1)
        detail = work_detail(self.planner, report["works"][0], JAN, JAN)
        self.assertEqual([c["fact"] for c in detail["children"]], [D(10), D(15)])
        self.assertTrue(all(c["limiting"] for c in detail["children"]))
        self.assertEqual(detail["records_count"], 1)

    def test_resources_are_snapshot_at_period_end_and_missing_is_not_zero(self):
        workspace = self.create([self.simple])
        for kind, kwargs in [
            ("labor", {"brigade": self.brigade, "count": 10}),
            ("equipment", {"equipment_type": self.equipment, "count": 3}),
            ("fuel", {"fuel_type": "DIESEL", "balance": 500, "liters": 310}),
        ]:
            ResourceMonthAllocation.objects.create(
                company=self.company,
                version=workspace.baseline_version,
                kind=kind,
                month=JAN,
                **kwargs,
            )
        self.approve(workspace.baseline_version)
        LaborFact.objects.create(
            company=self.company,
            construction_object=self.obj,
            brigade=self.brigade,
            date=END,
            actual_workers=0,
        )
        FuelFact.objects.create(
            company=self.company,
            construction_object=self.obj,
            date=END,
            fuel_type="DIESEL",
            actual_balance=400,
            actual_liters=20,
        )
        report = build_dashboard(self.planner, self.data(), today=date(2026, 2, 5))
        self.assertEqual(report["cutoff"], END)
        self.assertEqual(report["resources"]["labor"]["fact"], D(0))
        self.assertIsNone(report["resources"]["equipment"]["fact"])
        self.assertEqual(report["resources"]["fuel"]["plan"], D(500))
        self.assertEqual(report["resources"]["fuel"]["fact"], D(400))
        import json
        sections = {section["kind"]: section for section in report["resource_sections"]}
        labor_trend = json.loads(sections["labor"]["trend"])
        self.assertEqual(len(labor_trend["labels"]), 31)
        self.assertEqual(labor_trend["plan"], [10.0] * 31)
        self.assertIsNone(labor_trend["fact"][0])
        self.assertEqual(labor_trend["fact"][-1], 0.0)
        self.assertEqual(json.loads(sections["fuel"]["trend"])["plan"], [500.0] * 31)
        self.assertEqual(sections["labor"]["objects"][0]["total"]["plan"], D(10))
        self.assertEqual(sections["labor"]["objects"][0]["groups"][0]["total"]["plan"], D(10))
        current = build_dashboard(self.planner, self.data(), today=JAN.replace(day=15))
        self.assertEqual(current["resource_cutoff"], JAN.replace(day=14))
        self.assertEqual(current["cutoff"], JAN.replace(day=14))
        self.assertEqual(current["resources"]["labor"]["plan"], D(10))
        self.assertIsNone(current["resources"]["labor"]["fact"])
        partial_period = build_dashboard(self.planner, self.data(), today=JAN)
        future_trend = json.loads(partial_period["resource_sections"][0]["trend"])
        self.assertTrue(all(value is None for value in future_trend["fact"][1:]))
        self.assertTrue(
            all(r["label"] != "Расход" for r in report["resource_objects"][0]["rows"])
        )

    def test_future_period_has_no_actuals_or_resources(self):
        report = build_dashboard(self.planner, self.data(), today=date(2025, 12, 1))
        self.assertTrue(report["future"])
        self.assertEqual(report["fact"], 0)
        self.assertEqual(report["resource_objects"], [])
        self.assertIsNone(report["plan_to_date"])

    def test_prices_schedule_audit_correction_and_validation(self):
        work = self.simple
        with patch("apps.works.prices.timezone.localdate", return_value=JAN):
            change_price(self.planner, work.pk, D(12), JAN, "New price")
            change_price(self.planner, work.pk, D(20), JAN.replace(day=15), "Future")
            with self.assertRaises(ValidationError):
                change_price(self.planner, work.pk, D(1), date(2025, 12, 1))
        self.assertEqual(price_on(work, JAN), D(12))
        self.assertEqual(price_on(work, JAN.replace(day=15)), D(20))
        entry = work.price_history.last()
        entry.price = 2
        with self.assertRaises(ValidationError):
            entry.save()
        with self.assertRaises(ValidationError):
            entry.delete()
        self.assertEqual(work.price_history.count(), 3)
        with self.assertRaises(ValidationError):
            change_price(self.planner, work.pk, D(-1), date(2027, 1, 1))

    def test_dashboard_uses_corrected_shares_after_applied_schedule(self):
        from apps.planning.daily_schedule import create
        from apps.planning.models import DailySchedule

        self.b.weight = 50
        self.b.save(update_fields=["weight"])
        version = self.approve(self.create([self.composite]).baseline_version)
        schedule = create(self.planner, version, JAN)
        DailySchedule.objects.filter(pk=schedule.pk).update(status="APPLIED")
        entry = schedule.entries.get(kind="work")
        original = deepcopy(entry.metadata)
        before = build_dashboard(self.planner, self.data())["objects"][0]
        self.assertTrue(any("90,00%" in text for text in before["warnings"]))
        self.b.weight = 60
        self.b.save(update_fields=["weight"])
        after = build_dashboard(self.planner, self.data())["objects"][0]
        self.assertFalse(any("сумма долей" in text for text in after["warnings"]))
        self.assertEqual(before["plan"], after["plan"])
        entry.refresh_from_db()
        self.assertEqual(entry.metadata, original)

    def test_dashboard_shares_exclude_archived_components(self):
        self.approve(self.create([self.composite]).baseline_version)
        self.a.weight = 100
        self.a.save(update_fields=["weight"])
        self.b.is_archived = True
        self.b.save(update_fields=["is_archived"])
        report = build_dashboard(self.planner, self.data())["objects"][0]
        self.assertFalse(any("сумма долей" in text for text in report["warnings"]))
        self.a.weight = 40
        self.a.save(update_fields=["weight"])
        report = build_dashboard(self.planner, self.data())["objects"][0]
        self.assertTrue(any("сумма долей" in text for text in report["warnings"]))

    def test_warning_links_to_structure_and_back_with_filters(self):
        from apps.works.models import ComplexObject
        from django.utils.html import escape
        from urllib.parse import quote

        self.composite.complex_object = ComplexObject.objects.create(
            company=self.company, construction_object=self.obj,
            section=self.composite.section, name="УЗА 33")
        self.composite.save()
        self.b.weight = 50
        self.b.save(update_fields=["weight", "updated_at"])
        self.approve(self.create([self.composite]).baseline_version)
        self.client.force_login(self.planner)
        dashboard = reverse("dashboard:revenue") + "?mode=gpr&start=2026-01-01&end=2026-01-31"
        response = self.client.get(dashboard)
        detail = reverse("works:work_detail", args=[self.composite.pk])
        link = detail + "?return_to=" + quote(dashboard) + "#work-structure"
        self.assertContains(response, link)
        self.assertContains(response, "Перейти к работе →")
        self.assertContains(response, "УЗА 33")
        page = self.client.get(link)
        self.assertContains(page, 'id="work-structure"')
        self.assertContains(page, 'href="' + escape(dashboard) + '"')
        self.assertContains(page, "Вернуться к дашборду")

    def test_ui_drill_export_and_company_filters(self):
        workspace = self.create([self.simple, self.composite])
        self.approve(workspace.baseline_version)
        self.client.force_login(self.planner)
        params = {"mode": "gpr", "start": str(JAN), "end": str(END), "work": self.composite.pk}
        response = self.client.get(reverse("dashboard:revenue"), params)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Разбор отклонения")
        self.assertContains(response, "Выполнение всего периода")
        self.assertContains(response, "История цен")
        self.assertNotContains(response, "Расход ГСМ")
        params["work"] = 999999
        self.assertEqual(
            self.client.get(reverse("dashboard:revenue"), params).status_code, 403
        )
        response = self.client.get(
            reverse("dashboard:revenue_export"), {"mode": "gpr", "start": str(JAN), "end": str(END)}
        )
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(BytesIO(response.content))
        self.assertEqual(workbook.sheetnames, ["Выручка", "Ресурсы"])
        from apps.accounts.models import Company
        from apps.projects.models import Project

        other = Company.objects.create(name="other")
        project = Project.objects.create(company=other, name="Secret")
        response = self.client.get(
            reverse("dashboard:revenue"), {"project": project.pk}
        )
        self.assertContains(response, "Исправьте фильтры")
        self.assertNotContains(response, "Secret")

    def test_price_ui_rights_and_forged_edit_price(self):
        self.client.force_login(self.manager)
        self.assertEqual(
            self.client.get(
                reverse("works:price_change", args=[self.simple.pk])
            ).status_code,
            403,
        )
        self.client.force_login(self.planner)
        self.assertEqual(
            self.client.get(
                reverse("works:price_change", args=[self.simple.pk])
            ).status_code,
            200,
        )
        response = self.client.post(
            reverse("works:price_change", args=[self.simple.pk]),
            {"price": 12, "effective_from": "2027-01-01", "reason": "Contract"},
        )
        self.assertEqual(response.status_code, 302)
        entry = self.simple.price_history.last()
        self.assertEqual(entry.created_by, self.planner)
        self.assertEqual(entry.price, D(12))
        original = self.simple.price_history.first()
        response = self.client.post(
            reverse("works:price_change", args=[self.simple.pk]),
            {"price": 11, "reason": "Fix original", "corrects": original.pk},
        )
        self.assertEqual(response.status_code, 302)
        corrected = self.simple.price_history.get(corrects=original)
        self.assertEqual(corrected.effective_from, date.min)
        self.assertEqual(corrected.created_by, self.planner)

    def test_foreign_user_and_unapproved_plan(self):
        workspace = self.create([self.simple])
        report = build_dashboard(self.planner, self.data(), today=JAN)
        self.assertIsNone(report["plan"])
        from apps.accounts.models import User, Role

        master = User.objects.create_user(
            username="revenue-master",
            company=self.company,
            role=Role.objects.get(code="FOREMAN"),
        )
        self.client.force_login(master)
        response = self.client.get(reverse("dashboard:revenue"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("production:fact_day_workspace"))

    def test_zero_plan_percent_is_undefined(self):
        workspace = self.create([self.simple])
        workspace.baseline_version.work_allocations.update(quantity=0)
        self.approve(workspace.baseline_version)
        report = build_dashboard(self.planner, self.data(), today=JAN)
        self.assertEqual(report["plan"], 0)
        self.assertIsNone(report["percent_full"])

    def test_frozen_scheduled_prices_and_daily_actual_rates(self):
        with patch("apps.works.prices.timezone.localdate", return_value=JAN):
            scheduled = change_price(
                self.planner,
                self.simple.pk,
                D(20),
                JAN.replace(day=15),
                "New agreement",
            )
        workspace = self.create([self.simple])
        self.approve(workspace.baseline_version)
        for day in [JAN.replace(day=14), JAN.replace(day=15)]:
            DailyFact.objects.create(
                company=self.company,
                project_work=self.simple,
                date=day,
                actual_quantity=1,
            )
        change_price(
            self.planner,
            self.simple.pk,
            D(30),
            scheduled.effective_from,
            "Correction",
            scheduled,
        )
        report = build_dashboard(self.planner, self.data(), today=JAN.replace(day=15))
        row = report["works"][0]
        self.assertEqual(row["daily"][13]["plan_rate"], D(10))
        self.assertEqual(row["daily"][14]["plan_rate"], D(20))
        self.assertEqual(row["daily"][14]["fact_rate"], D(30))
        self.assertEqual(report["fact"], D(40))
        self.assertEqual(report["price_delta"], D(10))

    def test_fact_after_cutoff_is_excluded(self):
        workspace = self.create([self.simple])
        self.approve(workspace.baseline_version)
        for day, qty in [(JAN, 2), (JAN.replace(day=20), 100)]:
            DailyFact.objects.create(
                company=self.company,
                project_work=self.simple,
                date=day,
                actual_quantity=qty,
            )
        report = build_dashboard(self.planner, self.data(), today=JAN.replace(day=15))
        self.assertEqual(report["fact"], D(20))
        self.assertIsNone(report["works"][0]["daily"][19]["fact"])

    def test_explicit_version_and_legacy_snapshot_price(self):
        workspace = self.create([self.simple])
        self.approve(workspace.baseline_version)
        version = workspace.baseline_version
        version.refresh_from_db()
        snapshot = deepcopy(version.snapshot)
        for spec in snapshot["works"]:
            spec.pop("revenue_prices", None)
        from apps.planning.models import GlobalPlanVersion

        GlobalPlanVersion.objects.filter(pk=version.pk).update(snapshot=snapshot)
        version.refresh_from_db()
        original = self.simple.price_history.first()
        change_price(
            self.planner,
            self.simple.pk,
            D(99),
            original.effective_from,
            "Fix",
            original,
        )
        report = build_dashboard(
            self.planner, self.data(**{f"version_{self.obj.pk}": version}), today=JAN
        )
        self.assertEqual(report["works"][0]["daily"][0]["plan_rate"], D(10))

    def test_filter_applies_to_revenue_and_export(self):
        workspace = self.create([self.simple, self.composite])
        self.approve(workspace.baseline_version)
        report = build_dashboard(self.planner, self.data(works_q="Simple"), today=JAN)
        self.assertEqual([w["id"] for w in report["works"]], [self.simple.pk])
        self.client.force_login(self.planner)
        response = self.client.get(
            reverse("dashboard:revenue_export"),
            {"mode": "gpr", "start": str(JAN), "end": str(END), "works_q": "Simple"},
        )
        book = load_workbook(BytesIO(response.content))
        text = str(list(book["Выручка"].values))
        self.assertIn("Simple", text)
        self.assertNotIn("Composite", text)

    def test_unplanned_work_is_volume_deviation_not_price_deviation(self):
        workspace = self.create([self.simple])
        self.approve(workspace.baseline_version)
        DailyFact.objects.create(
            company=self.company,
            project_work=self.composite,
            work_item=self.a,
            date=JAN,
            actual_quantity=2,
        )
        DailyFact.objects.create(
            company=self.company,
            project_work=self.composite,
            work_item=self.b,
            date=JAN,
            actual_quantity=3,
        )
        report = build_dashboard(self.planner, self.data(), today=JAN)
        row = next(w for w in report["works"] if w["id"] == self.composite.pk)
        self.assertEqual(row["volume_delta"], D(100))
        self.assertEqual(row["price_delta"], D(0))
