from io import BytesIO
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.accounts.models import Company
from apps.planning import test_workspace as fixtures
from apps.projects.models import ConstructionObject, Project


class RevenueDefaultObjectsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.obj.name = "КТП"
        cls.obj.save(update_fields=["name"])

        def site(name, parent=None):
            return ConstructionObject.objects.create(
                company=cls.company, project=cls.obj.project, parent=parent, code=name, name=name,
            )

        cls.first = site("КТП-1", cls.obj)
        cls.second = site("КТП-2", cls.obj)
        cls.drilling = site("Бурводстрой", cls.obj)
        cls.nested = site("Участок", cls.first)
        cls.other = site("Другой объект")
        cls.hidden = site("Закрытый участок", cls.obj)
        cls.branch = [cls.obj, cls.first, cls.second, cls.drilling, cls.nested]
        cls.planner.assigned_objects.add(*cls.branch, cls.other)

    def setUp(self):
        self.client.force_login(self.planner)

    def dashboard(self, **params):
        page = self.client.get(reverse("dashboard:revenue"), params)
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context["form"].errors)
        return page.context

    def test_initial_and_display_only_queries_preselect_the_accessible_branch(self):
        for params in (
            {}, {"layout": "work"}, {"resource_layout": "group"}, {"staff": "direct"},
            {"find_work": "Монтаж", "find_resource": "КТП-2 сварщик"},
            {"labor_layout": "group", "equipment_layout": "resource", "fuel_layout": "project",
             "find_labor": "маш", "find_equipment": "кран", "find_fuel": "дизель"},
        ):
            with self.subTest(params=params):
                context = self.dashboard(**params)
                expected = [str(site.pk) for site in self.branch]
                self.assertCountEqual(context["form"]["objects"].value(), expected)
                self.assertCountEqual([row["object"] for row in context["object_rows"]], self.branch)
                self.assertCountEqual(parse_qs(urlsplit(context["export_url"]).query)["objects"], expected)
                for url in (context["export_url"], context["resource_export_url"]):
                    self.assertNotIn("find_", url)

    def test_direct_and_linked_excel_use_the_same_sites(self):
        for url in (reverse("dashboard:revenue_export"), self.dashboard()["export_url"]):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            sheet = load_workbook(BytesIO(response.content))["Выручка"]
            names = [row[0] for row in sheet.iter_rows(min_row=3, values_only=True) if row[0]]
            self.assertCountEqual(names, [site.name for site in self.branch])

    def test_explicit_filters_and_clearing_objects_do_not_reapply_the_default(self):
        context = self.dashboard(objects=self.other.pk)
        self.assertEqual([row["object"] for row in context["object_rows"]], [self.other])
        for params in ({"objects": ""}, {"project": self.obj.project_id}, {"start": "2026-01-01", "end": "2026-01-31"}):
            with self.subTest(params=params):
                context = self.dashboard(**params)
                self.assertFalse(context["form"]["objects"].value())
                self.assertCountEqual([row["object"] for row in context["object_rows"]], [*self.branch, self.other])

    def test_disabled_intermediate_node_does_not_hide_an_accessible_descendant(self):
        self.planner.assigned_objects.remove(self.first)
        selected = self.dashboard()["form"].cleaned_data["objects"]
        self.assertCountEqual(selected, [self.obj, self.second, self.drilling, self.nested])

    def test_disabled_root_is_not_a_valid_default(self):
        self.planner.assigned_objects.remove(self.obj)
        context = self.dashboard()
        self.assertFalse(context["form"]["objects"].value())
        self.assertIn(self.other, [row["object"] for row in context["object_rows"]])

    def test_only_accessible_roots_in_this_company_must_be_unambiguous(self):
        company = Company.objects.create(name="Вторая компания")
        project = Project.objects.create(company=company, name="СМР")
        ConstructionObject.objects.create(company=company, project=project, name="КТП")
        duplicate = ConstructionObject.objects.create(
            company=self.company, project=self.obj.project, code="duplicate", name=" ктп ",
        )
        self.assertCountEqual(self.dashboard()["form"].cleaned_data["objects"], self.branch)
        self.planner.assigned_objects.add(duplicate)
        self.assertFalse(self.dashboard()["form"]["objects"].value())
