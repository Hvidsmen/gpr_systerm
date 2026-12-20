from datetime import date
from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.planning import test_workspace as fixtures
from apps.planning.models import ResourceMonthAllocation
from apps.production.models import DailyFact, LaborFact
from apps.projects.models import ConstructionObject, Section
from apps.works.models import ProjectWork


class RevenueGprHierarchyTests(TestCase):
    end = date(2026, 2, 28)

    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.obj.name = "КТП"
        cls.obj.save(update_fields=["name"])
        workspace = fixtures.WorkspaceTests.create(cls, [cls.simple])
        version = workspace.baseline_version
        version.version_number = 6
        version.save(update_fields=["version_number"])
        version.work_allocations.filter(month=fixtures.FEB).update(quantity=4_100_000)
        ResourceMonthAllocation.objects.create(
            company=cls.company, version=version, kind="labor", month=fixtures.FEB, brigade=cls.brigade, count=10,
        )
        cls.v6 = fixtures.WorkspaceTests.approve(cls, version)
        # A newer approved plan must not replace the explicitly selected one.
        fixtures.WorkspaceTests.approve(cls, fixtures.WorkspaceTests.choose(cls, workspace, qty=220))
        cls.first = cls.add_site("КТП-1", quantity=50_000, workers=4)
        cls.second = cls.add_site("КТП-2", quantity=20_000, workers=3)
        cls.planner.assigned_objects.add(cls.first, cls.second)

    @classmethod
    def add_site(cls, name, *, quantity, workers):
        site = ConstructionObject.objects.create(
            company=cls.company, project=cls.obj.project, parent=cls.obj, code=name, name=name,
        )
        section = Section.objects.create(company=cls.company, construction_object=site, code="pipe", name="Нефтепровод")
        work = ProjectWork.objects.create(
            company=cls.company, section=section, code=name, name=f"Монтаж {name}", unit="м", unit_price=100,
        )
        DailyFact.objects.create(company=cls.company, project_work=work, date=cls.end, actual_quantity=quantity)
        LaborFact.objects.create(
            company=cls.company, construction_object=site, date=cls.end, brigade=cls.brigade, actual_workers=workers,
        )
        return site

    def setUp(self):
        self.client.force_login(self.planner)
        self.version_key = f"version_{self.obj.pk}"
        today = patch("apps.analytics.revenue.timezone.localdate", return_value=fixtures.MAR)
        today.start()
        self.addCleanup(today.stop)

    def dashboard(self, *sites):
        params = {
            "mode": "gpr", "start": str(fixtures.FEB), "end": str(self.end),
            "objects": [site.pk for site in sites], self.version_key: self.v6.pk,
        }
        page = self.client.get(reverse("dashboard:revenue"), params)
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context["form"].errors)
        return page.context

    def test_selected_gpr_rolls_child_facts_up_once_without_assigning_parent_plan_to_children(self):
        data = self.dashboard(self.obj, self.first, self.second)
        self.assertEqual([row["object"] for row in data["objects"]], [self.obj])
        root = data["objects"][0]
        self.assertIn("v6", root["plan_label"])
        for row in (root, data):
            self.assertEqual((row["plan"], row["plan_to_date"], row["fact"]), (41_000_000, 41_000_000, 7_000_000))
            self.assertEqual(row["delta"], -34_000_000)
        self.assertCountEqual(
            [(child["object"], child["plan"], child["fact"]) for child in root["children"]],
            [(self.first, None, 5_000_000), (self.second, None, 2_000_000)],
        )
        parent = data["tree_rows"][0]
        self.assertTrue(parent["expanded"])
        children = [row for row in data["tree_rows"] if row["parent"] == parent["key"] and row["level"] == "project"]
        self.assertCountEqual([row["name"] for row in children], [self.first.name, self.second.name])
        self.assertEqual([s["key"] for s in data["chart"]["shares"]], [parent["key"]])
        trend = data["chart"]["selections"][parent["key"]]
        self.assertEqual((trend["plan"][-1], trend["fact"][-1]), (41_000_000, 7_000_000))

    def test_macro_filter_includes_child_facts_in_resources_and_excel(self):
        data = self.dashboard(self.obj)
        labor, = data["resource_sections"]
        self.assertEqual([row["name"] for row in labor["objects"]], [self.obj.name])
        root = labor["objects"][0]
        self.assertEqual((root["total"]["plan"], root["total"]["fact"]), (10, 7))
        self.assertEqual(root["total"], labor["total"])
        self.assertEqual(root["own"]["total"]["plan"], 10)
        self.assertCountEqual([child["total"]["fact"] for child in root["children"]], [4, 3])
        url = data["export_url"]
        self.assertEqual(parse_qs(urlsplit(url).query)[self.version_key], [str(self.v6.pk)])
        sheet = load_workbook(BytesIO(self.client.get(url).content))["Выручка"]
        self.assertIn("v6", sheet["O3"].value)
        for row in (sheet[3], sheet[sheet.max_row]):
            self.assertEqual([cell.value for cell in row[2:5]], [41_000_000, 41_000_000, 7_000_000])
        children = [row for row in sheet if row[1].value in (self.first.name, self.second.name)]
        self.assertEqual(len(children), 2)
        self.assertTrue(all(sheet.row_dimensions[row[0].row].outlineLevel == 1 for row in children))
        self.assertCountEqual([(row[2].value, row[4].value) for row in children], [(None, 5_000_000), (None, 2_000_000)])

    def test_macro_filter_never_includes_unassigned_children(self):
        self.planner.assigned_objects.remove(self.second)
        data = self.dashboard(self.obj)
        self.assertEqual((data["plan"], data["fact"]), (41_000_000, 5_000_000))
        self.assertEqual(data["resources"]["labor"]["fact"], 4)
        self.assertNotIn(self.second, [row["object"] for row in data["object_rows"]])
