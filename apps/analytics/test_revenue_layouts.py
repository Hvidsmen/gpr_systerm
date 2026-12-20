from io import BytesIO
from unittest.mock import patch

from openpyxl import load_workbook

from django.test import TestCase
from django.urls import reverse

from apps.planning import test_workspace as fixtures
from apps.planning.models import DailySchedule, DailyScheduleEntry
from apps.production.models import DailyFact
from apps.projects.models import ConstructionObject, Section
from apps.works.models import ComplexObject, ProjectWork, ProjectWorkItem
from apps.works.progress import work_specification


def add_package(schedule, facility, name, unit, items, *, plan, fact):
    work = ProjectWork.objects.create(
        company=schedule.company, section=facility.section, complex_object=facility,
        code=name, name=name, kind="COMPOSITE", unit=unit, unit_price=100,
    )
    rows = []
    for sequence, (label, item_unit, weight) in enumerate(items):
        item = ProjectWorkItem.objects.create(
            company=schedule.company, project_work=work, sequence=sequence,
            name=label, unit=item_unit, weight=weight, quantity_per_unit=1,
        )
        rows.append({"date": fixtures.JAN.isoformat(), "item_id": item.pk, "quantity": str(plan)})
        DailyFact.objects.create(
            company=schedule.company, project_work=work, work_item=item,
            date=fixtures.JAN, actual_quantity=fact,
        )
    DailyScheduleEntry.objects.create(
        schedule=schedule, key=f"work:{work.pk}", kind="work", label=name,
        metadata=work_specification(work), rows=rows,
    )


class RevenueLayoutTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.obj.name = "КТП"
        cls.obj.save(update_fields=["name"])
        sites = []
        for number, plan, fact in [(1, 10, 5), (2, 20, 8)]:
            site = ConstructionObject.objects.create(
                company=cls.company, project=cls.obj.project, parent=cls.obj,
                code=f"ktp-{number}", name=f"КТП-{number}",
            )
            sites.append(site)
            section = Section.objects.create(
                company=cls.company, construction_object=site, code="uza", name="УЗА",
            )
            facility = ComplexObject.objects.create(
                company=cls.company, construction_object=site, section=section, name=f"УЗА {31 + number}",
            )
            schedule = DailySchedule.objects.create(
                company=cls.company, construction_object=site, month=fixtures.JAN,
                revision=1, status="APPLIED", created_by=cls.planner,
            )
            add_package(
                schedule, facility, "Монтаж линии", "компл",
                [("Прокладка кабеля", "м", 40), ("Подключение", "шт", 60)],
                plan=plan, fact=fact,
            )
            if number == 1:
                cls.schedule, cls.facility = schedule, facility
                add_package(
                    schedule, facility, "Монтаж знаков", "шт",
                    [("Монтаж знаков", "шт", 100)], plan=3, fact=2,
                )
        cls.first, cls.second = sites
        cls.planner.assigned_objects.add(*sites)

    def setUp(self):
        self.client.force_login(self.planner)

    def tree(self, layout=None):
        params = {"mode": "smg", "start": "2026-01-01", "end": "2026-01-31"}
        if layout:
            params["layout"] = layout
        with patch("apps.analytics.revenue.timezone.localdate", return_value=fixtures.FEB):
            page = self.client.get(reverse("dashboard:revenue"), params)
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context["form"].errors)
        rows = page.context["tree_rows"]
        keys = set()
        stack = []
        for row in rows:
            depth = row["depth"]
            self.assertTrue(row["key"])
            self.assertNotIn(row["key"], keys)
            keys.add(row["key"])
            self.assertIn(depth, range(len(stack) + 1))
            stack = stack[:depth]
            self.assertEqual(row["parent"], stack[-1] if stack else "")
            stack.append(row["key"])
        for metric in ("plan", "fact"):
            total = sum(row[metric] or 0 for row in rows if not row["parent"])
            self.assertEqual(total, page.context[metric])
        return rows

    @staticmethod
    def path(rows, row):
        by_key = {r["key"]: r for r in rows}
        path = []
        while row:
            path.append((row["level"], row["name"]))
            row = by_key.get(row["parent"])
        return list(reversed(path))

    def test_project_is_default_and_groups_by_construction_object(self):
        for layout in (None, "project"):
            with self.subTest(layout=layout):
                rows = self.tree(layout)
                self.assertEqual(
                    [(r["name"], r["plan"], r["fact"]) for r in rows if not r["parent"]],
                    [("КТП", 3300, 1500)],
                )
                first = next(r for r in rows if r["name"] == "Прокладка кабеля" and r["plan"] == 400)
                self.assertEqual(first["fact"], 200)
                self.assertEqual(self.path(rows, first), [
                    ("project", "КТП"), ("project", "КТП-1"), ("section", "УЗА"),
                    ("facility", "УЗА 32"), ("package", "Монтаж линии"), ("work", "Прокладка кабеля"),
                ])

    def test_section_layout_combines_the_same_section_without_project_nodes(self):
        rows = self.tree("section")
        self.assertNotIn("project", {r["level"] for r in rows})
        self.assertEqual(
            [(r["name"], r["plan"], r["fact"]) for r in rows if not r["parent"]],
            [("УЗА", 3300, 1500)],
        )
        second = next(r for r in rows if r["name"] == "Подключение" and r["plan"] == 1200)
        self.assertEqual(second["fact"], 480)
        self.assertEqual(self.path(rows, second), [
            ("section", "УЗА"), ("facility", "УЗА 33"), ("package", "Монтаж линии"), ("work", "Подключение"),
        ])

    def test_work_layout_sums_same_name_and_unit_and_keeps_each_facility(self):
        rows = self.tree("work")
        self.assertCountEqual(
            [(r["name"], r["plan"], r["fact"]) for r in rows if not r["parent"]],
            [("Прокладка кабеля", 1200, 520), ("Подключение", 1800, 780), ("Монтаж знаков", 300, 200)],
        )
        for site, facility, plan in [("КТП-1", "УЗА 32", 400), ("КТП-2", "УЗА 33", 800)]:
            leaf = next(r for r in rows if r["name"] == site and r["plan"] == plan)
            self.assertEqual(self.path(rows, leaf), [
                ("work", "Прокладка кабеля"), ("package", "Монтаж линии"),
                ("facility", facility), ("section", "УЗА"), ("project", "КТП"), ("project", site),
            ])

    def test_single_matching_component_replaces_package_in_all_layouts(self):
        for layout in ("project", "work", "section"):
            with self.subTest(layout=layout):
                signs = [r for r in self.tree(layout) if r["name"] == "Монтаж знаков"]
                self.assertEqual([(r["level"], r["plan"], r["fact"]) for r in signs], [("work", 300, 200)])

    def test_same_name_in_different_units_is_neither_a_duplicate_nor_one_total(self):
        add_package(
            self.schedule, self.facility, "Прокладка кабеля", "компл",
            [("Прокладка кабеля", "км", 100)], plan=2, fact=1,
        )
        rows = self.tree("work")
        cables = [r for r in rows if not r["parent"] and r["name"] == "Прокладка кабеля"]
        self.assertCountEqual([(r["plan"], r["fact"]) for r in cables], [(1200, 520), (200, 100)])
        package = next(r for r in rows if r["level"] == "package" and r["name"] == "Прокладка кабеля")
        self.assertEqual(self.path(rows, package), [("work", "Прокладка кабеля"), ("package", "Прокладка кабеля")])

    def test_reverse_volume_delta_includes_fact_from_site_without_plan(self):
        DailySchedule.objects.filter(construction_object=self.second).update(status="DRAFT")
        rows = self.tree("work")
        cable = next(row for row in rows if row["name"] == "Прокладка кабеля")
        self.assertEqual(cable["volume_plan_to_date"], 10)
        self.assertEqual(cable["volume_fact"], 13)
        self.assertEqual(cable["volume_deviation"], 3)
        site = next(row for row in rows if row["name"] == self.second.name and row["unit"] == "м")
        self.assertEqual(site["volume_fact"], 8)
        self.assertIsNone(site["volume_deviation"])

    def test_incomplete_weights_preserve_total_without_inventing_component_prices(self):
        add_package(
            self.schedule, self.facility, "Дополнительная линия", "компл",
            [("Прокладка кабеля", "м", 20), ("Осмотр", "шт", 0)], plan=2, fact=1,
        )
        for layout in ("project", "work", "section"):
            rows = self.tree(layout)
            residual = next(row for row in rows if row["name"] == "Нераспределённая стоимость")
            self.assertEqual((residual["plan"], residual["fact"]), (200, 100))
            survey = next(row for row in rows if row["name"] == "Осмотр")
            self.assertEqual((survey["plan"], survey["fact"], survey["volume_fact"]), (None, None, 1))
            if layout == "work":
                cable = next(row for row in rows if row["name"] == "Прокладка кабеля")
                self.assertTrue(cable["partial_amount"])
                self.assertEqual((cable["plan"], cable["volume_plan"]), (1200, 32))

    def test_export_matches_each_selected_tree_and_totals(self):
        for layout in ("project", "work", "section"):
            with self.subTest(layout=layout):
                rows = self.tree(layout)
                params = {"layout": layout, "start": "2026-01-01", "end": "2026-01-31"}
                with patch("apps.analytics.revenue.timezone.localdate", return_value=fixtures.FEB):
                    response = self.client.get(reverse("dashboard:revenue_export"), params)
                sheet = load_workbook(BytesIO(response.content))["Выручка"]
                self.assertEqual(sheet.max_row, len(rows) + 3)
                for index, row in enumerate(rows, start=3):
                    self.assertEqual(sheet.cell(index, 2).value, row["name"])
                    self.assertEqual(sheet.row_dimensions[index].outlineLevel, row["depth"])
                    self.assertEqual(sheet.cell(index, 3).value, row["plan"])
                    self.assertEqual(sheet.cell(index, 5).value, row["fact"])
                self.assertEqual(sheet.cell(sheet.max_row, 3).value, 3300)
                self.assertEqual(sheet.cell(sheet.max_row, 5).value, 1500)

    def test_explicit_gpr_uses_same_three_layouts_and_preserves_version(self):
        workspace = fixtures.WorkspaceTests.create(self, [self.composite])
        version = fixtures.WorkspaceTests.approve(self, workspace.baseline_version)
        version_key = f"version_{self.obj.pk}"
        for layout in ("project", "work", "section"):
            params = {
                "mode": "gpr", "layout": layout, version_key: version.pk,
                "start": "2026-01-01", "end": "2026-01-31", "objects": self.obj.pk,
            }
            with self.subTest(layout=layout), patch("apps.analytics.revenue.timezone.localdate", return_value=fixtures.FEB):
                response = self.client.get(reverse("dashboard:revenue"), params)
                rows = response.context["tree_rows"]
                parts = [row for row in rows if row["level"] == "work"]
                # The selected GPR belongs to the parent. Subprojects contribute
                # their own facts, never their monthly SMG plans.
                copies = 1 if layout == "work" else 2
                self.assertCountEqual(
                    [(row["name"], row["plan"]) for row in parts],
                    [("A", 12000), ("B", 18000), ("Монтаж знаков", None)]
                    + [("Подключение", None), ("Прокладка кабеля", None)] * copies,
                )
                roots = [r for r in rows if not r["parent"]]
                self.assertEqual(sum(r["plan"] or 0 for r in roots), 30000)
                self.assertEqual(sum(r["fact"] or 0 for r in roots), 1500)
                for option in response.context["layouts"]:
                    self.assertIn(f"{version_key}={version.pk}", option["url"])
