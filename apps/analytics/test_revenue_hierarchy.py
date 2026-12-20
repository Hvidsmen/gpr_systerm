from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from apps.planning import test_workspace as fixtures
from apps.planning.models import DailySchedule, DailyScheduleEntry
from apps.production.models import DailyFact
from apps.projects.models import ConstructionObject, Section
from apps.works.models import ProjectWork
from apps.works.progress import work_specification


class RevenueHierarchyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.obj.name = "КТП"
        cls.obj.save(update_fields=["name"])
        cls.first = cls.add_site("КТП-1", plan=100, fact=50)
        cls.second = cls.add_site("КТП-2", plan=30, fact=28)
        cls.planner.assigned_objects.add(cls.first, cls.second)

    @classmethod
    def add_site(cls, name, *, plan, fact):
        site = ConstructionObject.objects.create(
            company=cls.company, project=cls.obj.project, parent=cls.obj, code=name, name=name
        )
        section = Section.objects.create(
            company=cls.company, construction_object=site, code="pipe", name="Нефтепровод"
        )
        work = ProjectWork.objects.create(
            company=cls.company, section=section, code=name, name=f"Монтаж {name}", unit="м", unit_price=10
        )
        schedule = DailySchedule.objects.create(
            company=cls.company, construction_object=site, month=fixtures.JAN,
            revision=1, status="APPLIED", created_by=cls.planner,
        )
        DailyScheduleEntry.objects.create(
            schedule=schedule, key=f"work:{work.pk}", kind="work", label=work.name,
            metadata=work_specification(work),
            rows=[{"date": fixtures.JAN.isoformat(), "item_id": None, "quantity": str(plan)}],
        )
        DailyFact.objects.create(
            company=cls.company, project_work=work, date=fixtures.JAN, actual_quantity=fact
        )
        return site

    def setUp(self):
        self.client.force_login(self.planner)

    def dashboard(self, *objects):
        params = {"mode": "smg", "start": "2026-01-01", "end": "2026-01-31"}
        if objects:
            params["objects"] = [obj.pk for obj in objects]
        with patch("apps.analytics.revenue.timezone.localdate", return_value=fixtures.FEB):
            page = self.client.get(reverse("dashboard:revenue"), params)
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context["form"].errors)
        return page

    def test_parent_summarizes_children_once_in_table_totals_and_charts(self):
        page = self.dashboard(self.obj, self.first, self.second)
        data = page.context
        self.assertEqual([row["object"] for row in data["objects"]], [self.obj])
        parent = data["objects"][0]
        self.assertCountEqual([row["object"] for row in parent["children"]], [self.first, self.second])
        for row in (parent, data):
            self.assertEqual(row["plan"], 1300)
            self.assertEqual(row["plan_to_date"], 1300)
            self.assertEqual(row["fact"], 780)
            self.assertEqual(row["percent_date"], 60)
            self.assertEqual(row["delta"], -520)
        self.assertFalse(parent["missing_smg"])
        self.assertFalse(data["partial_smg"])
        self.assertNotContains(page, "Нет СМГ")
        chart = data["chart"]
        key = f"object-{self.obj.pk}"
        self.assertEqual([item["key"] for item in chart["shares"]], [key])
        selection = chart["selections"][key]
        self.assertEqual(selection["plan"][-1], 1300)
        self.assertEqual(selection["fact"][-1], 780)
        self.assertCountEqual(
            [item["key"] for item in selection["shares"]],
            [f"object-{self.first.pk}", f"object-{self.second.pk}"],
        )

    def test_parent_filter_includes_descendants(self):
        parent = self.dashboard(self.obj).context
        self.assertEqual(parent["plan"], 1300)
        self.assertEqual(parent["fact"], 780)

    def test_child_filter_excludes_siblings(self):
        child = self.dashboard(self.second).context
        self.assertEqual([row["object"] for row in child["objects"]], [self.second])
        self.assertEqual(child["plan"], 300)
        self.assertEqual(child["fact"], 280)

    def test_parent_filter_does_not_grant_access_to_an_unassigned_child(self):
        self.planner.assigned_objects.remove(self.second)
        page = self.dashboard(self.obj)
        self.assertEqual(page.context["plan"], 1000)
        self.assertEqual(page.context["fact"], 500)
        self.assertNotContains(page, self.second.name)

    def test_missing_schedule_is_labeled_on_the_child_and_its_facts_still_roll_up(self):
        DailySchedule.objects.filter(construction_object=self.second).update(status="DRAFT")
        page = self.dashboard()
        parent = page.context["objects"][0]
        self.assertEqual(parent["object"], self.obj)
        self.assertFalse(parent["missing_smg"])
        self.assertNotIn("Нет СМГ", parent["plan_label"])
        self.assertEqual(parent["plan"], 1000)
        self.assertEqual(parent["fact"], 780)
        self.assertTrue(page.context["partial_smg"])
        child = next(row for row in parent["children"] if row["object"] == self.second)
        self.assertIsNone(child["plan"])
        self.assertEqual(child["fact"], 280)
        self.assertContains(page, "Нет СМГ за 01.2026")

    def test_parent_own_facts_are_included_once_alongside_children(self):
        DailyFact.objects.create(
            company=self.company, project_work=self.simple, date=fixtures.JAN, actual_quantity=5,
        )
        page = self.dashboard(self.obj)
        self.assertEqual(page.context["plan"], 1300)
        self.assertEqual(page.context["fact"], 830)
        root = page.context["tree_rows"][0]
        subtotals = [row for row in page.context["tree_rows"] if row["parent"] == root["key"]]
        self.assertEqual(sum(row["fact"] for row in subtotals), 830)
        self.assertEqual(root["fact"], 830)
